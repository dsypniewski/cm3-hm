"""Algorithm tests against values from the vendor's native library."""

import json
from pathlib import Path

import pytest

from custom_components.cm3hm.cm3hm import body_composition, f32, standard_bmi

NATIVE = json.loads((Path(__file__).parent / "fixtures" / "standard_bmi_native.json").read_text())


@pytest.mark.parametrize("age", [0, 5, 12, 17])
@pytest.mark.parametrize("male", [True, False])
def test_standard_bmi_under_18_every_height(age: int, male: bool) -> None:
    for height, bmi in enumerate(NATIVE["under_18_by_height_cm"]):
        assert standard_bmi(height, age, male) == f32(bmi), height


def test_standard_bmi_adults() -> None:
    for height in range(301):
        assert standard_bmi(height, 18, True) == f32(NATIVE["adult_male"])
        assert standard_bmi(height, 65, False) == f32(NATIVE["adult_female"])


# (weight, height, male, age, impedance) -> values from ICBodyFatAlgorithm::calc
REFERENCE = [
    ((35.0, 140, False, 10, 650.0), dict(bmi=17.9, body_fat_pct=20.7, muscle_pct=74.7,
        water_pct=55.5, bmr_kcal=880, body_age=10, target_weight_kg=35.7, obesity_degree_pct=98)),
    ((52.4, 165, True, 15, 520.0), dict(bmi=19.2, body_fat_pct=9.8, muscle_pct=85.7,
        water_pct=60.4, bmr_kcal=1369, body_age=15, target_weight_kg=58.3, obesity_degree_pct=89)),
    ((60.0, 160, False, 25, 600.0), dict(bmi=23.4, body_fat_pct=32.1, target_weight_kg=53.8,
        obesity_degree_pct=111)),
]


@pytest.mark.parametrize(("args", "want"), REFERENCE)
def test_reference_values(args, want) -> None:
    got = body_composition(*args)
    for key, value in want.items():
        assert got[key] == pytest.approx(value, abs=1e-3), key


def test_target_weight_without_impedance_for_child() -> None:
    got = body_composition(35.0, 140, False, 10, 0.0)
    assert got["target_weight_kg"] == pytest.approx(35.7, abs=1e-3)
    assert got["obesity_degree_pct"] == 98
    assert "body_fat_pct" not in got
