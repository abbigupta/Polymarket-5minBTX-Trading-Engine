import math

import btc_quant_core as core
import pytest


def test_cpp_calculations_are_exposed() -> None:
    assert core.log_return(100.0, 110.0) == math.log(1.1)
    assert core.velocity(core.Sample(100.0, 0.0), core.Sample(104.0, 2.0)) == 2.0


def test_analysis_is_inspectable() -> None:
    metrics = core.analyze(
        [core.Sample(100.0, 0.0), core.Sample(101.0, 1.0), core.Sample(103.0, 2.0)]
    )
    velocity = next(metric for metric in metrics if metric.name == "Velocity")
    assert velocity.value == 2.0
    assert velocity.formula
    assert dict(velocity.inputs)["elapsed_seconds"] == 1.0


def test_probability_and_risk() -> None:
    probability = core.gbm_up_probability(100.0, 100.0, 31_557_600.0, 0.2)
    assert probability == pytest.approx(0.460172162722971)
    assert core.expected_value(0.62, 0.55, 0.01, 0.005) == pytest.approx(0.055)
