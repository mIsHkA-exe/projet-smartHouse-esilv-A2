"""Temperature alert (P02, section 6.3).

Corrected temperature: T = temperature - TEMP_OFFSET_C.
Setpoint S: TEMP_SETPOINT_DEFAULT_C by default, adjustable in the dashboard
(TEMP_SETPOINT_MIN_C to TEMP_SETPOINT_MAX_C, steps of 0.5 degC), stored in
the settings table. It does not go through MQTT.

    alert             opens when     closes when
    temperature_high  T > S + 2      T <= S + 1.5
    temperature_low   T < S - 2      T >= S - 1.5

Evaluated at each accepted measurement. An alert already open is not
reopened. A setpoint change applies from the next measurement.
"""

from __future__ import annotations

import logging
import math

from . import config
from .contract import MeasurementMsg
from .storage import ALERT_TEMPERATURE_HIGH, ALERT_TEMPERATURE_LOW, Storage

log = logging.getLogger(__name__)

SETPOINT_STEP_C = 0.5


def corrected_temperature(temperature: float) -> float:
    """Remove the self-heating bias of the BME680 (TO VERIFY)."""
    return temperature - config.TEMP_OFFSET_C


def get_setpoint(storage: Storage) -> float:
    text = storage.get_setting(config.TEMP_SETPOINT_KEY)
    if text is None:
        return config.TEMP_SETPOINT_DEFAULT_C
    try:
        return _check_setpoint(float(text))
    except ValueError:
        log.warning("invalid stored setpoint %r: default used", text)
        return config.TEMP_SETPOINT_DEFAULT_C


def set_setpoint(storage: Storage, value: float, updated_by: str, at: int) -> float:
    """Store a new setpoint (raises ValueError if out of range or step)."""
    value = _check_setpoint(float(value))
    storage.set_setting(config.TEMP_SETPOINT_KEY, str(value), updated_by, at)
    log.info("temperature setpoint set to %.1f by %s", value, updated_by)
    return value


def _check_setpoint(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("setpoint is not a number")
    if not config.TEMP_SETPOINT_MIN_C <= value <= config.TEMP_SETPOINT_MAX_C:
        raise ValueError(f"setpoint out of range: {value}")
    if not (value / SETPOINT_STEP_C).is_integer():
        raise ValueError(f"setpoint is not a multiple of {SETPOINT_STEP_C}: {value}")
    return value


class AlertService:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def register(self, router) -> None:
        router.add_listener(MeasurementMsg, self.on_measurement)

    def on_measurement(self, msg: MeasurementMsg, at: int) -> None:
        self.evaluate(corrected_temperature(msg.temperature), get_setpoint(self.storage), at)

    def evaluate(self, temperature: float, setpoint: float, at: int) -> None:
        tolerance = config.TEMP_TOLERANCE_C
        margin = tolerance - config.TEMP_HYSTERESIS_C
        self._apply(ALERT_TEMPERATURE_HIGH, at,
                    open_now=temperature > setpoint + tolerance,
                    close_now=temperature <= setpoint + margin, temperature=temperature)
        self._apply(ALERT_TEMPERATURE_LOW, at,
                    open_now=temperature < setpoint - tolerance,
                    close_now=temperature >= setpoint - margin, temperature=temperature)

    def _apply(self, alert_type: str, at: int, open_now: bool, close_now: bool,
               temperature: float) -> None:
        current = self.storage.current_alert(alert_type)
        if current is None and open_now:
            self.storage.open_alert(alert_type, at)
            log.warning("alert %s opened (T = %.1f degC)", alert_type, temperature)
        elif current is not None and close_now:
            self.storage.close_alert(alert_type, at)
            log.info("alert %s closed (T = %.1f degC)", alert_type, temperature)
