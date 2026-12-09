"""Pure, framework-free weather and load risk classification engine."""

from dataclasses import dataclass
from enum import IntEnum


class RiskLevel(IntEnum):
    """Discrete checkpoint risk levels ordered from lowest to highest severity."""

    LOW = 0
    MODERATE = 1
    HIGH = 2
    SEVERE = 3
    NO_TRAVEL = 4

    @property
    def label(self) -> str:
        """Human-readable name for the risk level."""
        return _RISK_LABELS[self]


_RISK_LABELS: dict[RiskLevel, str] = {
    RiskLevel.LOW: "Low",
    RiskLevel.MODERATE: "Moderate",
    RiskLevel.HIGH: "High",
    RiskLevel.SEVERE: "Severe",
    RiskLevel.NO_TRAVEL: "No Travel",
}

_WIND_BOUNDS: tuple[tuple[float, bool, RiskLevel], ...] = (
    (25.0, False, RiskLevel.LOW),
    (35.0, False, RiskLevel.MODERATE),
    (45.0, False, RiskLevel.HIGH),
    (55.0, False, RiskLevel.SEVERE),
)

_RAIN_BOUNDS: tuple[tuple[float, bool, RiskLevel], ...] = (
    (0.10, False, RiskLevel.LOW),
    (0.25, False, RiskLevel.MODERATE),
    (0.50, False, RiskLevel.HIGH),
    (1.00, True, RiskLevel.SEVERE),
)

_SNOW_BOUNDS: tuple[tuple[float, bool, RiskLevel], ...] = (
    (0.5, False, RiskLevel.LOW),
    (1.0, False, RiskLevel.MODERATE),
    (2.0, False, RiskLevel.HIGH),
    (3.0, True, RiskLevel.SEVERE),
)


@dataclass(frozen=True)
class CheckpointAssessment:
    """Risk assessment for a single route checkpoint.

    Note:
        ``wind`` is the load-adjusted wind risk level (after applying truck
        weight escalation rules), while ``base_wind`` preserves the unadjusted
        wind threshold classification before load adjustments.
    """

    level: RiskLevel
    wind: RiskLevel
    base_wind: RiskLevel
    rain: RiskLevel
    snow: RiskLevel
    reasons: list[str]


def _validate_non_negative(value: float, name: str) -> None:
    if value < 0:
        raise ValueError(f"{name} must be non-negative, got {value}")


def _classify_by_bounds(
    value: float,
    name: str,
    bounds: tuple[tuple[float, bool, RiskLevel], ...],
) -> RiskLevel:
    _validate_non_negative(value, name)
    for limit, inclusive, level in bounds:
        if (value <= limit) if inclusive else (value < limit):
            return level
    return RiskLevel.NO_TRAVEL


def classify_wind(wind_mph: float) -> RiskLevel:
    """Classify base wind speed risk without load adjustments."""
    return _classify_by_bounds(wind_mph, "wind_mph", _WIND_BOUNDS)


def classify_rain(rain_in_hr: float) -> RiskLevel:
    """Classify rain intensity risk in inches per hour."""
    return _classify_by_bounds(rain_in_hr, "rain_in_hr", _RAIN_BOUNDS)


def classify_snow(snow_in_hr: float) -> RiskLevel:
    """Classify snow intensity risk in inches per hour."""
    return _classify_by_bounds(snow_in_hr, "snow_in_hr", _SNOW_BOUNDS)


def assess_checkpoint(
    wind_mph: float,
    rain_in_hr: float,
    snow_in_hr: float,
    load_lb: float,
) -> CheckpointAssessment:
    """Assess overall checkpoint risk across wind, rain, snow, and load weight.

    Rules:
        - Base thresholds classify wind, rain, snow into Low..No Travel, and
          the highest condition level wins (``max``).
        - Load escalations apply to wind: 35–44.9 mph with load > 40,000 lb
          escalates to Severe; 45–54.9 mph with load > 30,000 lb escalates
          to No Travel; >= 55 mph is No Travel regardless of load.
        - ``wind`` in the returned assessment is load-adjusted, while
          ``base_wind`` preserves the unadjusted wind threshold level.
    """
    _validate_non_negative(load_lb, "load_lb")

    base_wind = classify_wind(wind_mph)
    rain_level = classify_rain(rain_in_hr)
    snow_level = classify_snow(snow_in_hr)

    wind_level = base_wind
    reasons: list[str] = []

    if wind_mph >= 55.0:
        wind_level = RiskLevel.NO_TRAVEL
        reasons.append(f"Wind {wind_mph:.1f} mph (>= 55 mph): No Travel for any load")
    elif 45.0 <= wind_mph < 55.0 and load_lb > 30_000.0:
        wind_level = RiskLevel.NO_TRAVEL
        reasons.append(
            f"Wind {wind_mph:.1f} mph (base {base_wind.label}) escalated to "
            f"No Travel for load {load_lb:,.0f} lb (> 30,000 lb)"
        )
    elif 35.0 <= wind_mph < 45.0 and load_lb > 40_000.0:
        wind_level = max(base_wind, RiskLevel.SEVERE)
        reasons.append(
            f"Wind {wind_mph:.1f} mph (base {base_wind.label}) escalated to "
            f"Severe for load {load_lb:,.0f} lb (> 40,000 lb)"
        )
    elif wind_level > RiskLevel.LOW:
        reasons.append(f"Wind {wind_mph:.1f} mph: {wind_level.label}")

    if rain_level > RiskLevel.LOW:
        reasons.append(f"Rain {rain_in_hr:.2f} in/hr: {rain_level.label}")

    if snow_level > RiskLevel.LOW:
        reasons.append(f"Snow {snow_in_hr:.2f} in/hr: {snow_level.label}")

    overall = max(wind_level, rain_level, snow_level)

    return CheckpointAssessment(
        level=overall,
        wind=wind_level,
        base_wind=base_wind,
        rain=rain_level,
        snow=snow_level,
        reasons=reasons,
    )
