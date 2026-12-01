"""Estimated consumption (D15, section 6.9).

No multimeter (U43): every value is an ESTIMATE from datasheet currents.
Energy of one element = supply voltage x current x duration, the durations
being the cumulated counters of the durations table.

The counters restart at 0 when the board restarts ("depuis" smaller than
the previous value): a new segment starts, and the total of one counter
is the sum of its last value in each segment.

    element            duration used              current
    status light green voyant_vert                CURRENT_LIGHT_GREEN_MA
    status light red   voyant_rouge x 0.5 (blink) CURRENT_LIGHT_RED_MA
    camera, capture    camera                     CURRENT_CAMERA_CAPTURE_MA
    camera, idle       depuis - camera            CURRENT_CAMERA_IDLE_MA
    Wi-Fi, reception   depuis                     CURRENT_WIFI_RX_MA
    buzzer (L293D)     buzzer                     CURRENT_BUZZER_MA + CURRENT_L293D_MA

An element whose current is not known yet (None), and the buzzer while
BUZZER_INSTALLED is False, is not counted: it is listed in `excluded` so
that the dashboard can say so. Never counted (the dashboard says so too):
Wi-Fi transmissions, the BME680, the HC-SR04 and the board at rest.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from . import config
from .storage import Storage

MS_PER_HOUR = 3_600_000

# Elements (dashboard labels are in French, in the dashboard).
LIGHT_GREEN = "light_green"
LIGHT_RED = "light_red"
CAMERA_CAPTURE = "camera_capture"
CAMERA_IDLE = "camera_idle"
WIFI_RX = "wifi_rx"
BUZZER = "buzzer"

_COUNTERS = ("since_ms", "buzzer_ms", "light_green_ms", "light_red_ms", "camera_ms")


@dataclass(frozen=True)
class Totals:
    """Cumulated durations over all segments, in ms."""

    since_ms: int = 0
    buzzer_ms: int = 0
    light_green_ms: int = 0
    light_red_ms: int = 0
    camera_ms: int = 0
    segments: int = 0


@dataclass(frozen=True)
class ElementEnergy:
    name: str
    current_ma: float
    duration_ms: int       # duration actually lit / running (red: x LIGHT_RED_DUTY)
    energy_mwh: float


@dataclass(frozen=True)
class EnergyEstimate:
    voltage_v: float
    elements: tuple[ElementEnergy, ...]
    excluded: tuple[str, ...]   # elements not counted (current unknown, buzzer absent)
    total_mwh: float
    segments: int


def total_durations(rows: Iterable[Mapping]) -> Totals:
    """Sum the last counters of each segment (rows in reception order)."""
    finished = [0] * len(_COUNTERS)
    last: tuple[int, ...] | None = None
    segments = 0
    for row in rows:
        values = tuple(row[name] for name in _COUNTERS)
        if last is None or values[0] < last[0]:   # first row, or board restart
            if last is not None:
                finished = [a + b for a, b in zip(finished, last)]
            segments += 1
        last = values
    if last is not None:
        finished = [a + b for a, b in zip(finished, last)]
    return Totals(*finished, segments=segments)


def _energy_mwh(current_ma: float, duration_ms: float) -> float:
    # V x mA x h = mWh
    return config.SUPPLY_VOLTAGE_V * current_ma * duration_ms / MS_PER_HOUR


def _buzzer_current() -> float | None:
    if not config.BUZZER_INSTALLED:
        return None
    return config.CURRENT_BUZZER_MA + (config.CURRENT_L293D_MA or 0.0)


def estimate(rows: Iterable[Mapping]) -> EnergyEstimate:
    totals = total_durations(rows)
    parts = [
        (LIGHT_GREEN, config.CURRENT_LIGHT_GREEN_MA, totals.light_green_ms),
        (LIGHT_RED, config.CURRENT_LIGHT_RED_MA,
         round(totals.light_red_ms * config.LIGHT_RED_DUTY)),
        (CAMERA_CAPTURE, config.CURRENT_CAMERA_CAPTURE_MA, totals.camera_ms),
        (CAMERA_IDLE, config.CURRENT_CAMERA_IDLE_MA, max(0, totals.since_ms - totals.camera_ms)),
        (WIFI_RX, config.CURRENT_WIFI_RX_MA, totals.since_ms),
        (BUZZER, _buzzer_current(), totals.buzzer_ms),
    ]
    elements = tuple(
        ElementEnergy(name, current, duration, _energy_mwh(current, duration))
        for name, current, duration in parts if current is not None
    )
    return EnergyEstimate(
        voltage_v=config.SUPPLY_VOLTAGE_V,
        elements=elements,
        excluded=tuple(name for name, current, _ in parts if current is None),
        total_mwh=sum(e.energy_mwh for e in elements),
        segments=totals.segments,
    )


def estimate_between(storage: Storage, start: int, end: int) -> EnergyEstimate:
    return estimate(storage.durations_between(start, end))
