import pytest

from stt_service.domain.models import mock_allowed_units


@pytest.mark.parametrize(
    "duration_ms,ratio,units",
    [
        (23000, 0.5, 1),
        (5000, 1.0, 1),
        (1800000, 0.5, 60),
        (1801000, 0.5, 60),
        (23000, 0, 0),
        (15000, 1.0, 1),
        (15001, 1.0, 2),
        (15001, 0.5, 1),
        (150000, 0.3, 3),
    ],
)
def test_cost_ratio_budget_uses_rounded_baseline(duration_ms, ratio, units):
    assert mock_allowed_units(duration_ms, ratio) == units
