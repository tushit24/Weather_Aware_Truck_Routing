"""Pure pytest unit tests for trips.services.risk (no Django dependency)."""

import pytest

from trips.services.risk import (
    RiskLevel,
    assess_checkpoint,
    classify_rain,
    classify_snow,
    classify_wind,
)


class TestRiskLevelEnum:
    def test_ordering_and_values(self):
        assert RiskLevel.LOW == 0
        assert RiskLevel.MODERATE == 1
        assert RiskLevel.HIGH == 2
        assert RiskLevel.SEVERE == 3
        assert RiskLevel.NO_TRAVEL == 4
        assert RiskLevel.LOW < RiskLevel.MODERATE < RiskLevel.HIGH < RiskLevel.SEVERE < RiskLevel.NO_TRAVEL


class TestWindThresholds:
    @pytest.mark.parametrize(
        ("wind_mph", "expected"),
        [
            (0.0, RiskLevel.LOW),
            (24.9, RiskLevel.LOW),
            (25.0, RiskLevel.MODERATE),
            (34.9, RiskLevel.MODERATE),
            (35.0, RiskLevel.HIGH),
            (44.9, RiskLevel.HIGH),
            (45.0, RiskLevel.SEVERE),
            (54.9, RiskLevel.SEVERE),
            (55.0, RiskLevel.NO_TRAVEL),
            (80.0, RiskLevel.NO_TRAVEL),
        ],
    )
    def test_wind_boundaries(self, wind_mph: float, expected: RiskLevel):
        assert classify_wind(wind_mph) == expected

    def test_negative_wind_raises(self):
        with pytest.raises(ValueError):
            classify_wind(-0.1)


class TestRainThresholds:
    @pytest.mark.parametrize(
        ("rain_in_hr", "expected"),
        [
            (0.0, RiskLevel.LOW),
            (0.099, RiskLevel.LOW),
            (0.10, RiskLevel.MODERATE),
            (0.249, RiskLevel.MODERATE),
            (0.25, RiskLevel.HIGH),
            (0.499, RiskLevel.HIGH),
            (0.50, RiskLevel.SEVERE),
            (1.00, RiskLevel.SEVERE),
            (1.01, RiskLevel.NO_TRAVEL),
        ],
    )
    def test_rain_boundaries(self, rain_in_hr: float, expected: RiskLevel):
        assert classify_rain(rain_in_hr) == expected

    def test_negative_rain_raises(self):
        with pytest.raises(ValueError):
            classify_rain(-0.01)


class TestSnowThresholds:
    @pytest.mark.parametrize(
        ("snow_in_hr", "expected"),
        [
            (0.0, RiskLevel.LOW),
            (0.49, RiskLevel.LOW),
            (0.5, RiskLevel.MODERATE),
            (0.99, RiskLevel.MODERATE),
            (1.0, RiskLevel.HIGH),
            (1.99, RiskLevel.HIGH),
            (2.0, RiskLevel.SEVERE),
            (3.0, RiskLevel.SEVERE),
            (3.01, RiskLevel.NO_TRAVEL),
        ],
    )
    def test_snow_boundaries(self, snow_in_hr: float, expected: RiskLevel):
        assert classify_snow(snow_in_hr) == expected

    def test_negative_snow_raises(self):
        with pytest.raises(ValueError):
            classify_snow(-0.1)


class TestAssessCheckpointAndLoadRules:
    def test_all_low_conditions(self):
        result = assess_checkpoint(wind_mph=10.0, rain_in_hr=0.05, snow_in_hr=0.1, load_lb=45_000)
        assert result.level == RiskLevel.LOW
        assert result.wind == RiskLevel.LOW
        assert result.base_wind == RiskLevel.LOW
        assert result.rain == RiskLevel.LOW
        assert result.snow == RiskLevel.LOW
        assert result.reasons == []

    @pytest.mark.parametrize(
        ("wind_mph", "load_lb", "expected_level", "expected_base_wind", "expect_escalation"),
        [
            # 34.9 + 50,000 lb stays Moderate (not in 35-44 range)
            (34.9, 50_000, RiskLevel.MODERATE, RiskLevel.MODERATE, False),
            # 35-44 mph range + >40,000 lb -> Severe
            (35.0, 40_000, RiskLevel.HIGH, RiskLevel.HIGH, False),
            (35.0, 40_001, RiskLevel.SEVERE, RiskLevel.HIGH, True),
            (44.9, 40_000, RiskLevel.HIGH, RiskLevel.HIGH, False),
            (44.9, 40_001, RiskLevel.SEVERE, RiskLevel.HIGH, True),
            # 45-54 mph range + >30,000 lb -> No Travel
            (45.0, 30_000, RiskLevel.SEVERE, RiskLevel.SEVERE, False),
            (45.0, 30_001, RiskLevel.NO_TRAVEL, RiskLevel.SEVERE, True),
            (54.9, 30_000, RiskLevel.SEVERE, RiskLevel.SEVERE, False),
            (54.9, 30_001, RiskLevel.NO_TRAVEL, RiskLevel.SEVERE, True),
            # >=55 mph -> No Travel for any load (including 0 lb)
            (55.0, 0, RiskLevel.NO_TRAVEL, RiskLevel.NO_TRAVEL, False),
        ],
    )
    def test_wind_load_rules(
        self,
        wind_mph: float,
        load_lb: float,
        expected_level: RiskLevel,
        expected_base_wind: RiskLevel,
        expect_escalation: bool,
    ):
        result = assess_checkpoint(wind_mph=wind_mph, rain_in_hr=0.0, snow_in_hr=0.0, load_lb=load_lb)
        assert result.level == expected_level
        assert result.wind == expected_level
        assert result.base_wind == expected_base_wind
        assert len(result.reasons) == 1
        if expect_escalation:
            assert "escalated" in result.reasons[0].lower()
        else:
            assert "escalated" not in result.reasons[0].lower()

    def test_worst_condition_wins_rain(self):
        result = assess_checkpoint(wind_mph=24.9, rain_in_hr=1.01, snow_in_hr=0.5, load_lb=20_000)
        assert result.level == RiskLevel.NO_TRAVEL
        assert result.wind == RiskLevel.LOW
        assert result.rain == RiskLevel.NO_TRAVEL
        assert result.snow == RiskLevel.MODERATE
        assert len(result.reasons) == 2

    def test_worst_condition_wins_snow(self):
        result = assess_checkpoint(wind_mph=25.0, rain_in_hr=0.50, snow_in_hr=3.01, load_lb=20_000)
        assert result.level == RiskLevel.NO_TRAVEL
        assert result.wind == RiskLevel.MODERATE
        assert result.rain == RiskLevel.SEVERE
        assert result.snow == RiskLevel.NO_TRAVEL
        assert len(result.reasons) == 3

    def test_worst_condition_wins_over_load_escalation(self):
        # Wind 44.9 + 40,001 lb escalates wind to Severe, while snow 3.01 is No Travel
        result = assess_checkpoint(wind_mph=44.9, rain_in_hr=0.0, snow_in_hr=3.01, load_lb=40_001)
        assert result.base_wind == RiskLevel.HIGH
        assert result.wind == RiskLevel.SEVERE
        assert result.snow == RiskLevel.NO_TRAVEL
        assert result.level == RiskLevel.NO_TRAVEL
        assert any("escalated" in r.lower() for r in result.reasons)

    def test_negative_load_raises(self):
        with pytest.raises(ValueError):
            assess_checkpoint(wind_mph=10.0, rain_in_hr=0.0, snow_in_hr=0.0, load_lb=-1.0)
