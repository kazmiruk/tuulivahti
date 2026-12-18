"""M8 imbalance battery accounting on synthetic quarters."""

from __future__ import annotations

import numpy as np

from tuulivahti.engine.imbalance_direction import proba_to_sign, simulate_battery_quarter


def test_imbalance_battery__discharge_profit_when_imb_above_da() -> None:
    # Export 0.25 MWh at 120 €/MWh, no fee/degradation for hand check.
    profit = simulate_battery_quarter(
        action_sign=-1,
        p_imb=120.0,
        energy_mwh=0.25,
        fee=0.0,
        degradation=0.0,
    )
    assert profit == 0.25 * 120.0


def test_imbalance_proba_to_sign__idle_below_threshold() -> None:
    classes = np.array([-1.0, 0.0, 1.0])
    proba = np.array([[0.4, 0.2, 0.4]])
    assert proba_to_sign(proba, classes, 0.55)[0] == 0
    proba = np.array([[0.1, 0.1, 0.8]])
    assert proba_to_sign(proba, classes, 0.55)[0] == 1


def test_imbalance_battery__charge_cost_when_imb_high() -> None:
    profit = simulate_battery_quarter(
        action_sign=1,
        p_imb=120.0,
        energy_mwh=0.25,
        fee=1.15,
        degradation=10.0,
    )
    assert profit == -(0.25 * 120.0 + 1.15 * 0.25 + 10.0 * 0.25)
