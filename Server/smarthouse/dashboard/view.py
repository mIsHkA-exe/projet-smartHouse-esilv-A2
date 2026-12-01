"""What the dashboard shows: French texts, Paris time, units, charts.

Pure functions (no NiceGUI) so that they can be tested. Times are stored
in ms UTC; they are converted to Paris time only here, for display.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping

from .. import config
from ..alerts import corrected_temperature
from ..commands import CommandStatus, Unavailable
from ..contract import Alarm, Command, StatusLight
from ..energy import (
    BUZZER, CAMERA_CAPTURE, CAMERA_IDLE, LIGHT_GREEN, LIGHT_RED, WIFI_RX, EnergyEstimate,
)
from ..storage import ALERT_TEMPERATURE_HIGH, ALERT_TEMPERATURE_LOW

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS


# --- Paris time (no tzdata on Windows: EU summer-time rule) ----------------
def _last_sunday(year: int, month: int) -> int:
    """Day of the month of the last Sunday."""
    next_month = datetime(year + (month == 12), month % 12 + 1, 1)
    last_day = next_month - timedelta(days=1)
    return last_day.day - (last_day.weekday() + 1) % 7


def paris_offset_ms(ms_utc: int) -> int:
    """UTC+1, or UTC+2 from the last Sunday of March 01:00 UTC to the last
    Sunday of October 01:00 UTC (EU rule, used by France)."""
    utc = datetime.fromtimestamp(ms_utc / 1000, tz=timezone.utc)
    start = datetime(utc.year, 3, _last_sunday(utc.year, 3), 1, tzinfo=timezone.utc)
    end = datetime(utc.year, 10, _last_sunday(utc.year, 10), 1, tzinfo=timezone.utc)
    return 2 * HOUR_MS if start <= utc < end else HOUR_MS


def paris_datetime(ms_utc: int) -> datetime:
    offset = paris_offset_ms(ms_utc)
    return datetime.fromtimestamp((ms_utc + offset) / 1000, tz=timezone.utc).replace(
        tzinfo=timezone(timedelta(milliseconds=offset)))


def format_time(ms_utc: int) -> str:
    return paris_datetime(ms_utc).strftime("%H:%M")


def format_datetime(ms_utc: int) -> str:
    return paris_datetime(ms_utc).strftime("%d/%m %H:%M")


def format_duration_min(ms: int) -> str:
    minutes = max(1, math.ceil(ms / MINUTE_MS))
    return f"{minutes} min"


# --- labels ---------------------------------------------------------------
ALARM_LABELS = {Alarm.LATENT: "latent", Alarm.INTRUSION: "intrusion", Alarm.ALERT: "alerte"}
LIGHT_LABELS = {StatusLight.GREEN: "vert fixe", StatusLight.RED: "rouge clignotant"}

COMMAND_LABELS = {
    Command.GET_IMAGES: "Obtenir les images",
    Command.STOP_STREAM: "Arrêter la diffusion",
    Command.ALERT: "Arrêter et alerter l'intrus",
    Command.STOP_BUZZER: "Arrêter le buzzer",
    Command.REARM: "Réarmer",
}
WORD_LABELS = {command.value: label for command, label in COMMAND_LABELS.items()}

STATUS_LABELS = {
    CommandStatus.PENDING: "en attente",
    CommandStatus.NO_RESPONSE: "sans réponse",
    CommandStatus.NOT_SENT: "non envoyée",
    CommandStatus.OK: "ok",
    CommandStatus.REFUSED: "refusée",
    CommandStatus.UNKNOWN: "inconnue",
}

UNAVAILABLE_MESSAGES = {
    Unavailable.BOARD_OFFLINE: "Commande impossible, carte hors ligne",
    Unavailable.BROKER_DISCONNECTED: "Commande impossible, serveur déconnecté du broker",
}

ALERT_LABELS = {
    ALERT_TEMPERATURE_HIGH: "Température trop haute",
    ALERT_TEMPERATURE_LOW: "Température trop basse",
}

ENERGY_LABELS = {
    LIGHT_GREEN: "Voyant, vert",
    LIGHT_RED: "Voyant, rouge (clignotant)",
    CAMERA_CAPTURE: "Caméra, capture",
    CAMERA_IDLE: "Caméra, repos",
    WIFI_RX: "Module Wi-Fi, réception",
    BUZZER: "Buzzer (L293D)",
}
ENERGY_NEVER_COUNTED = ("Non comptés : émissions Wi-Fi, BME680, HC-SR04 et carte au repos.")

BUZZER_ABSENT = "Buzzer non câblé"
TEMPERATURE_BIAS_NOTE = "mesure du capteur, biais possible de +1 à 3 °C"
UNPROTECTED_WARNING = ("Mode non protégé (HTTP, sans certificat) : réservé à la phase 1 "
                       "de la démonstration E6.")

PERIODS = {"1 h": HOUR_MS, "24 h": DAY_MS, "7 j": 7 * DAY_MS, "30 j": 30 * DAY_MS}


# --- status banner --------------------------------------------------------
def board_text(online: bool | None, changed_at: int | None) -> str:
    if online is None:
        return "Carte : état inconnu (aucun message reçu)"
    if online:
        return "Carte en ligne"
    if changed_at is None:
        return "Carte hors ligne"
    return f"Carte hors ligne depuis {format_time(changed_at)}"


def broker_text(connected: bool) -> str:
    return "Serveur connecté au broker" if connected else "Serveur déconnecté du broker"


def restart_text(restart_at: int | None) -> str | None:
    return None if restart_at is None else f"Redémarrage détecté à {format_time(restart_at)}"


# --- measurements -----------------------------------------------------------
def temperature_text(temperature: float) -> str:
    return f"{corrected_temperature(temperature):.1f} °C"


def pressure_text(pressure_pa: int) -> str:
    return f"{pressure_pa / 100:.1f} hPa"


def gas_text(gas_ohm: int, seq: int, gas_valid: bool) -> str:
    if gas_valid:
        return f"{gas_ohm / 1000:.1f} kΩ"
    remaining_s = max(0, config.GAS_WARMUP_SEQ - seq) * config.MEASUREMENT_PERIOD_S
    return f"Gaz : chauffe en cours (encore {math.ceil(remaining_s / 60)} min)"


def measurement_age_text(received_at: int, now: int) -> str:
    """'dernière mesure à HH:MM', or its age once it is stale."""
    age = now - received_at
    if age > config.STALE_MEASUREMENT_S * 1000:
        return f"dernière mesure il y a {format_duration_min(age)}"
    return f"dernière mesure à {format_time(received_at)}"


# --- energy ------------------------------------------------------------------
def energy_text(mwh: float) -> str:
    return f"≈ {mwh:.1f} mWh (estimation, sans mesure)"


def energy_lines(estimate: EnergyEstimate) -> list[tuple[str, str]]:
    lines = [(ENERGY_LABELS[e.name], energy_text(e.energy_mwh)) for e in estimate.elements]
    lines.append(("Total", energy_text(estimate.total_mwh)))
    return lines


def energy_excluded_text(estimate: EnergyEstimate) -> str | None:
    if not estimate.excluded:
        return None
    names = ", ".join(ENERGY_LABELS[name] for name in estimate.excluded)
    return f"Non comptés pour l'instant (consommation inconnue ou absent) : {names}."


# --- charts --------------------------------------------------------------------
def downsample(points: Iterable[tuple[int, float]], start: int, end: int,
               buckets: int = 300) -> list[list[float]]:
    """Average the points per time bucket (30 days = 172 800 measurements)."""
    width = max(1, (end - start) / buckets)
    sums: dict[int, list[float]] = {}
    for at, value in points:
        index = int((at - start) // width)
        bucket = sums.setdefault(index, [0.0, 0.0, 0])
        bucket[0] += at
        bucket[1] += value
        bucket[2] += 1
    return [[round(s[0] / s[2]), round(s[1] / s[2], 2)] for _, s in sorted(sums.items())]


def to_paris_axis(ms_utc: float) -> float:
    """Shift a time so that a chart in UTC mode shows Paris time."""
    return ms_utc + paris_offset_ms(int(ms_utc))


def chart_series(rows: Iterable[Mapping], start: int, end: int) -> dict[str, list]:
    """Series of the four curves (valid gas values only), Paris time axis."""
    rows = list(rows)
    series = {
        "temperature": downsample(((r["received_at"], corrected_temperature(r["temperature"]))
                                   for r in rows), start, end),
        "humidity": downsample(((r["received_at"], r["humidity"]) for r in rows), start, end),
        "pressure": downsample(((r["received_at"], r["pressure_pa"] / 100) for r in rows),
                               start, end),
        "gas": downsample(((r["received_at"], r["gas_ohm"] / 1000)
                           for r in rows if r["gas_valid"]), start, end),
    }
    return {name: [[to_paris_axis(at), value] for at, value in points]
            for name, points in series.items()}


def chart_options(title: str, unit: str, points: list, band: tuple[float, float] | None = None
                  ) -> dict:
    """ECharts options of one curve (band = setpoint +/- tolerance)."""
    series = {"type": "line", "showSymbol": False, "data": points, "name": title}
    if band is not None:
        series["markArea"] = {"silent": True, "itemStyle": {"color": "rgba(76, 175, 80, 0.12)"},
                              "data": [[{"yAxis": band[0]}, {"yAxis": band[1]}]]}
    return {
        "useUTC": True,   # the times are already shifted to Paris time
        "title": {"text": f"{title} ({unit})", "textStyle": {"fontSize": 13}},
        "tooltip": {"trigger": "axis"},
        "grid": {"left": 45, "right": 10, "top": 35, "bottom": 30},
        "xAxis": {"type": "time"},
        "yAxis": {"type": "value", "scale": True},
        "series": [series],
    }
