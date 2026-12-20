"""CM3-HM broadcast protocol and ICOMON WLA07 body-composition algorithm.

Pure Python, no Home Assistant or Bluetooth imports.

* Frame format: ICOMON ICBleBroadcastScaleProtocol (libICBleProtocol.so in the
  vendor app). Company-ID low byte 0xAC, high byte = XOR key; data[6:12] holds
  the payload; frame types 0xAD weight, 0xA6 / 0xAF impedance.
* Body composition: ICBodyFatAlgorithmWLA07 + post-processing of
  ICBodyFatAlgorithm::calc (libICBodyFatAlgorithms.so), float32 arithmetic
  included. Verified against the original arm64 library in an emulator
  (over 30,000 inputs; body water is 0.1 % off in about 1 case in 10,000).
"""

from __future__ import annotations

from bisect import bisect_left
import struct
from dataclasses import dataclass
from typing import Optional

ICOMON_CID_LOW = 0xAC
FRAME_WEIGHT, FRAME_IMP, FRAME_IMP_HR = 0xAD, 0xA6, 0xAF
UNITS = {0: "kg", 1: "lb", 2: "st", 3: "jin"}


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


# =========================================================================== #
#  Advertisement decoding  (ICBleBroadcastScaleProtocol)
# =========================================================================== #
@dataclass
class Frame:
    company_id: int
    frame_type: int
    payload: bytes            # 6 de-XORed bytes
    unit: int

    @property
    def value(self) -> int:
        return int.from_bytes(self.payload[:4], "big")

    def as_dict(self) -> dict:
        v, p = self.value, self.payload
        d = {"frame_type": f"0x{self.frame_type:02X}", "unit": UNITS.get(self.unit, self.unit),
             "payload": p.hex().upper()}
        if self.frame_type == FRAME_WEIGHT:
            kg_div = v >> 18 & 7
            d.update(weight_g=v & 0x3FFFF, weight_kg=round_weight(v & 0x3FFFF, kg_div),
                     kg_scale_division=kg_div, lb_scale_division=v >> 21 & 7,
                     stable=bool(v >> 31), electrodes=8 if v >> 24 & 1 else 4,
                     supports_hr=bool(v >> 25 & 1))
        elif self.frame_type == FRAME_IMP:
            d.update(impedance=float(p[0] << 8 | p[1]), hr=p[2], bfa_type=p[3])
        elif self.frame_type == FRAME_IMP_HR:
            d.update(impedance=(p[2] << 8 | p[3]) / 10.0, hr=p[1])
        return d


def decode_manufacturer_data(company_id: int, data: bytes) -> Optional[Frame]:
    """One manufacturer-data entry, company ID removed (as bleak/Android give it)."""
    if (company_id & 0xFF) != ICOMON_CID_LOW or len(data) < 12:
        return None
    key = company_id >> 8 & 0xFF
    p = bytes(b ^ key for b in data[6:12])
    if (sum(p[:5]) & 0x1F) != (p[5] & 0x1F):
        return None
    return Frame(company_id, p[4], p, p[5] >> 5 & 7)


def decode_raw_hex(hexstr: str) -> Optional[Frame]:
    """Raw AD payload *with* the 2-byte company ID in front, e.g. 'ACA0...'."""
    raw = bytes.fromhex(hexstr.replace(" ", "").replace(":", ""))
    if len(raw) < 14:
        return None
    return decode_manufacturer_data(raw[0] | raw[1] << 8, raw[2:])


def round_weight(grams: int, division: int) -> float:
    """ICCommon::gunit_general (kg): division 0=0.01, 1=0.02, 2=0.05, 3=0.1, 4=0.2 kg."""
    kg = f32(grams / 1000.0)
    if division in (0, 1, 2):
        x = f32(kg * 1000.0)
    elif division in (3, 4):
        x = f32(kg * 100.0)
    else:
        return kg
    if int(f32(x * 10.0)) % 10 >= 9:
        x = f32(x + 1.0)
    i = int(x)
    if division in (0, 3):
        n = int((i + 5) / 10.0)
    elif division in (1, 4):
        if i % 10 == 9:
            i += 10
        q = int(i / 10.0)
        n = q + (q & 1)
    else:  # 2
        q = int((i + 20) / 10.0)
        n = (q + 5 if q % 10 >= 5 else q) - q % 10
    return f32(n / (10.0 if division in (3, 4) else 100.0))


def correct_impedance(imp: float, weight_kg: float) -> float:
    """Adjustment done by the SDK's broadcast worker before the algorithm."""
    if imp >= 1500.0:
        imp = ((weight_kg * 10.0 * -0.4) + (imp - 1000.0)) / 0.6 / 10.0
    if imp > 1500.0:
        imp /= 10.0
    return imp


# =========================================================================== #
#  Body composition  (libICBodyFatAlgorithms: ICBodyFatAlgorithmWLA07 + calc)
# =========================================================================== #
# rows (height, weight*10, age, impedance*10, constant) / 10000, [female, male]
_T = [(-3332, 7509, 196, 72, 227193), (-3315, 6216, 183, 85, 225540),           # fat
      (31860, 19340, -2060, -1320, -1645560), (28670, 38940, -4080, -1235, -1576650),
      (87700, 297300, 12800, -6030, 517500), (93900, 375800, -3200, -6925, 97000),   # water
      (75432, 99474, -34382, -3090, -2882821), (75037, 131523, -43376, -3486, -3117751),
      (-1651, 2628, 649, 24, 123445), (-2675, 4200, 1462, 123, 139871),              # visceral
      (-11165, 15784, 4615, 415, 832548), (-7471, 9161, 4184, 517, 542267)]          # body age


def _cdiv(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _round1(v100: float) -> float:
    v = int(v100)
    base, d = _cdiv(v, 10) * 10, v - _cdiv(v, 10) * 10
    base += 10 if d > 4 else (-10 if d < -4 else 0)
    return f32(f32(base) / 100.0)


def _round_frac1(x: float) -> float:
    ip = int(x)
    frac = f32(x - ip)
    t = f32(frac * 10.0)
    r = t + 1.0 if f32(t - int(t)) > 0.5 else t
    r = f32(int(r) / 10.0)
    if r == 0.0 and frac > 0.99:
        r = 1.0
    return f32(r + ip)


class _WLA07:
    def __init__(self, w10, h, age, imp10, male):
        self.w10, self.h, self.age, self.imp10, self.m = w10, h, age, imp10, int(male)

    def E(self, row):
        c = _T[row + self.m]
        t = f32(f32(self.h) * c[0])
        t = f32(t + f32(f32(self.age) * c[2]))
        t = f32(t + f32(f32(self.imp10 * c[3]) / 10.0))
        t = f32(t + c[4])
        t = f32(t + f32(f32(self.w10 * c[1]) / 10.0))
        return f32(t / 10000.0)

    def bfr(self):
        v = f32(f32(self.E(0) / self.w10) * 1000.0)
        return min(max(v, 5.0), 45.0)

    def muscle_mass(self):
        f3 = f32(self.E(2) / 10.0)
        f4 = f32(f32(f32(self.w10 / 10.0) + f32(f32(self.w10 * self.bfr()) / -1000.0)) - f3)
        if f4 >= 4.0:
            return f32(f32(f4 - 4.0) + f3)
        if f4 > 1.0:
            return f3
        return f32(f32(f4 - 1.0) + f3)

    def water(self, mm):
        f5 = f32(f32(self.E(4) / self.w10) * 10.0)
        f4 = f32(f32(f32(mm - f32(f32(self.w10 * f5) / 1000.0)) / self.w10) * 1000.0)
        if f4 >= 32.0 or f4 <= 5.0:
            k = -32.0 if f4 >= 32.0 else -5.0
            f5 = f32(f32(f32(mm + f32(f32(self.w10 * k) / 1000.0)) / self.w10) * 1000.0)
        return min(max(_round1(f32(f5 * 100.0)), 20.0), 85.0)

    def protein(self, mm):
        f6 = min(max(f32(f32(self.E(4) / self.w10) * 10.0), 20.0), 85.0)
        f2 = f32(f32(f32(mm - f32(f32(self.w10 * f6) / 1000.0)) / self.w10) * 1000.0)
        return 32.0 if f2 >= 32.0 else (5.0 if f2 <= 5.0 else f2)


# Standard BMI under 18 (ICAlgCommon::getStandardBMI): (tallest height in cm, BMI).
# The SDK uses the same values for both sexes and every age below 18; taller than the
# last row means 22.0. Generated from the native function at every height 0-300 cm.
_CHILD_STD_BMI = (
    (85, 23.4), (86, 22.7), (87, 22.0), (88, 21.3), (89, 20.7), (90, 20.2), (91, 19.6),
    (92, 19.2), (93, 18.7), (95, 18.3), (96, 17.7), (97, 17.3), (98, 17.0), (99, 16.8),
    (100, 16.5), (101, 16.3), (102, 16.2), (103, 16.1), (104, 15.9), (105, 15.7),
    (106, 15.6), (108, 15.5), (110, 15.4), (116, 15.5), (118, 15.6), (120, 15.7),
    (121, 15.8), (123, 15.9), (124, 16.1), (125, 16.2), (126, 16.3), (127, 16.4),
    (128, 16.5), (129, 16.6), (130, 16.8), (131, 16.9), (132, 17.0), (133, 17.1),
    (134, 17.3), (135, 17.5), (136, 17.6), (137, 17.7), (138, 17.9), (139, 18.0),
    (140, 18.2), (141, 18.3), (142, 18.5), (143, 18.6), (144, 18.7), (145, 18.9),
    (146, 19.1), (147, 19.2), (148, 19.4), (149, 19.5), (150, 19.6), (151, 19.8),
    (152, 19.9), (153, 20.1), (154, 20.2), (155, 20.3), (156, 20.4), (157, 20.6),
    (158, 20.7), (159, 20.8), (160, 20.9), (161, 21.0), (162, 21.1), (163, 21.2),
    (164, 21.3), (165, 21.4), (166, 21.5), (167, 21.6), (168, 21.7), (169, 21.8),
    (171, 21.9),
)
_CHILD_LIMITS = [h for h, _ in _CHILD_STD_BMI]


def standard_bmi(height_cm: int, age: int, male: bool) -> float:
    """BMI the SDK's target weight is based on (float32, as the SDK returns it)."""
    if age >= 18:
        return 22.0 if male else 21.0
    i = bisect_left(_CHILD_LIMITS, int(height_cm))
    return f32(_CHILD_STD_BMI[i][1]) if i < len(_CHILD_STD_BMI) else 22.0


def body_composition(weight_kg: float, height_cm: int, male: bool, age: int,
                     impedance: float) -> dict:
    """Same values the vendor app takes from ICBodyFatAlgorithms.calc (WLA07)."""
    h = int(height_cm)
    w10 = f32(f32(weight_kg) * 10.0)
    bmi = f32((w10 * 1000.0) / (h * h))
    bmi = 185.5 if bmi >= 185.5 else max(bmi, 4.0)
    out = {"bmi": _round1(bmi * 100.0)}
    hm = f32(h / 100.0)
    std_w = _round_frac1(f32(f32(hm * hm) * standard_bmi(h, age, male)))
    out["target_weight_kg"] = std_w
    out["obesity_degree_pct"] = int(_round_frac1(weight_kg / std_w * 100.0))
    if f32(impedance) < 10.0:
        return out

    c = _WLA07(w10, h, age, f32(f32(impedance) * 10.0), male)
    bfr, mm = c.bfr(), c.muscle_mass()

    u = int(c.E(8) * 10.0)
    if u > 9:
        u = 590 if u >= 590 else u - u % 10 + (5 if u % 10 >= 6 else 0)
    vf = f32(u / 10.0)
    vf = 59.0 if vf >= 59.0 else (1.0 if vf <= 1.0 else vf)

    bmr = c.E(6)
    bmr = 400.0 if bmr <= 400.0 else (3500.0 if bmr >= 3501.0 else bmr)

    bone = f32((w10 / 10.0 + (w10 * bfr) / -1000.0) - mm)
    bone = 4.0 if bone >= 4.0 else (1.0 if bone <= 1.0 else bone)

    body_age = age
    if age > 14:
        body_age = int(c.E(10))
        body_age = 80 if body_age > 79 else (15 if body_age < 16 else body_age)

    smm = f32(w10 * 0.1745 / 10.0 + h * 0.2573 + 2.4269 * c.m - 0.0161 * age
              + (c.imp10 * -0.017) / 10.0 - 20.2165)
    ratio = f32(smm / mm)
    if ratio >= 0.7:
        smm = f32(mm * 0.7)
    elif ratio <= 0.45:
        smm = f32(mm * 0.45)

    bfr_r = _round1(bfr * 100.0)
    out.update(
        body_fat_pct=bfr_r,
        muscle_pct=_round1(f32((mm * 10.0 / w10) * 100.0) * 100.0),
        skeletal_muscle_pct=_round1(f32(f32(f32(smm * 10.0) / w10) * 100.0) * 100.0),
        subcutaneous_fat_pct=_round1(f32((0.72 - 0.0002 * bfr) * bfr) * 100.0),
        visceral_fat=_round1(vf * 100.0),
        bone_mass_kg=_round1(bone * 100.0),
        water_pct=_round1(c.water(mm) * 100.0),
        protein_pct=_round1(c.protein(mm) * 100.0),
        bmr_kcal=int(bmr),
        body_age=body_age,
        lean_mass_kg=round((100.0 - bfr_r) * weight_kg / 100.0, 2),   # as the app computes it
    )
    return out


# --------------------------------------------------------------------------- #
#  Measurement assembly (same flow as ICWeightScaleBroadcastWoker)
# --------------------------------------------------------------------------- #
IMPEDANCE_WAIT_S = 5.0       # the SDK waits 5 s after a stable weight for impedance
REPEAT_SUPPRESS_S = 30.0     # the scale keeps repeating its final frames


@dataclass
class Measurement:
    timestamp: float
    weight_kg: float
    impedance: Optional[float] = None
    heart_rate: Optional[int] = None


class MeasurementAssembler:
    """Feed decoded frames; returns a finished Measurement when one is complete.

    A stable weight opens a measurement. It's finished when an impedance frame
    arrives, or when the caller calls `timeout()` IMPEDANCE_WAIT_S later.
    """

    def __init__(self) -> None:
        self.pending: Optional[Measurement] = None
        self.live_weight: Optional[float] = None
        self._last_final = (0.0, -1e9)

    def feed(self, frame: Frame, now: float) -> tuple[str, Optional[Measurement]]:
        """Returns (event, measurement). event: 'live', 'stable', 'complete' or ''."""
        d = frame.as_dict()
        if frame.frame_type == FRAME_WEIGHT:
            w = round(d["weight_kg"], 2)
            if not d["stable"]:
                if w > 0 and w != self.live_weight:
                    self.live_weight = w
                    return "live", None
                return "", None
            last_w, last_t = self._last_final
            if w <= 0 or (w == last_w and now - last_t < REPEAT_SUPPRESS_S):
                return "", None
            self._last_final = (w, now)
            self.live_weight = None
            self.pending = Measurement(now, w)
            return "stable", None
        if frame.frame_type in (FRAME_IMP, FRAME_IMP_HR) and self.pending:
            m, self.pending = self.pending, None
            m.impedance = round(correct_impedance(d["impedance"], m.weight_kg), 1)
            m.heart_rate = d["hr"] or None
            return "complete", m
        return "", None

    def timeout(self) -> Optional[Measurement]:
        m, self.pending = self.pending, None
        return m
