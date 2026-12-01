"""Server configuration.

Two kinds of values:
- validated operating parameters: plain constants below, versioned in Git
  (they are not secrets, the team must be able to read them);
- secrets and machine-specific paths: read from ``Server/.env``, never
  committed (model: ``Server/.env.example``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Server/ folder (this file is Server/smarthouse/config.py).
SERVER_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = SERVER_DIR / ".env"

# --- Temperature alert (P02, validated 22/11/2026) --------------------
TEMP_SETPOINT_DEFAULT_C = 20.0   # adjustable in the dashboard
TEMP_SETPOINT_MIN_C = 10.0
TEMP_SETPOINT_MAX_C = 30.0
TEMP_TOLERANCE_C = 2.0           # alert outside setpoint +/- tolerance
TEMP_HYSTERESIS_C = 0.5          # alert cleared 0.5 degC inside the band
# The BME680 heats itself: reading biased by +1 to 3 degC.
# Corrected temperature = temperature - TEMP_OFFSET_C.
TEMP_OFFSET_C = 0.0              # TO VERIFY: gas_warmup_test, phase B

# --- Retention (validated 22/11/2026) --------------------------------
DATA_RETENTION_DAYS = 30         # measurements, durations, states, alerts, logs
IMAGE_RETENTION_DAYS = 7         # encrypted images (sync-netsec-v10)

# --- Board behaviour (contract v0.10) ---------------------------------
MEASUREMENT_PERIOD_S = 15        # board sends measurements every 15 s
DURATIONS_PERIOD_S = 60
# Gas resistance rises sharply after each board start (9.5 -> ~90 kOhm).
# Counted on seq, which restarts at 0 on reboot (a Wi-Fi drop does not
# restart the warm-up).
GAS_WARMUP_S = 600               # TO VERIFY: gas_warmup_test, phase A
GAS_WARMUP_SEQ = GAS_WARMUP_S // MEASUREMENT_PERIOD_S   # seq >= 40

# Plausible BME680 values (contract v0.10 section 3.3): outside = rejected.
TEMPERATURE_MIN_C = -40.0
TEMPERATURE_MAX_C = 85.0
HUMIDITY_MIN_PCT = 0.0
HUMIDITY_MAX_PCT = 100.0
PRESSURE_MIN_PA = 30_000
PRESSURE_MAX_PA = 110_000
GAS_MIN_OHM = 1                  # gas > 0 Ohm

# Plausible intrusion distance, bounds EXCLUDED (contract v0.10 section 3.5).
DISTANCE_MIN_CM = 4.0
DISTANCE_MAX_CM = 385.0

# Buzzer driven by an L293D (D46): treated as absent until it is tested.
BUZZER_INSTALLED = False         # becomes True after the L293D buzzer test

# --- Images (contract v0.10 section 3.7) ------------------------------
STREAM_MAX_S = 60                # server sends ARRETER_DIFFUSION after 60 s
IMAGE_ABANDON_S = 10             # incomplete image dropped 10 s after announce

# --- Commands --------------------------------------------------------
COMMAND_ACK_TIMEOUT_S = 10       # PROPOSED: shown "sans reponse" after 10 s

# --- Dashboard display -----------------------------------------------
STALE_MEASUREMENT_S = 45         # PROPOSED: 3 missed measurements

# --- Estimated consumption (D15, Electronics datasheets) -------------
SUPPLY_VOLTAGE_V = 5.0           # TO VERIFY: ~4.7 V on USB
# Status light (D45): currents to be provided by Electronics (resistors
# of the RGB LED). None = not counted in the estimate (section 11).
CURRENT_LIGHT_GREEN_MA: float | None = None
CURRENT_LIGHT_RED_MA: float | None = None
LIGHT_RED_DUTY = 0.5             # red blinks at 1 Hz: lit half of the time
CURRENT_CAMERA_CAPTURE_MA = 300.0  # TO VERIFY
CURRENT_CAMERA_IDLE_MA = 20.0    # TO VERIFY
CURRENT_WIFI_RX_MA = 88.0        # TO VERIFY
CURRENT_BUZZER_MA = 30.0         # TO VERIFY, excluded while not installed
CURRENT_L293D_MA: float | None = None          # to be provided (added to the buzzer)

# --- Dashboard access (PROPOSED) -------------------------------------
LOGIN_MAX_FAILURES = 5           # failures from one address ...
LOGIN_WINDOW_S = 900             # ... within 15 min ...
LOGIN_BLOCK_S = 900              # ... block that address for 15 min
SESSION_IDLE_S = 900             # logout after 15 min of inactivity
SESSION_MAX_S = 28_800           # session lasts 8 h at most

# --- MQTT (contract v0.10 section 5) ----------------------------------
MQTT_CLIENT_ID = "smarthouse-serveur"
MQTT_KEEPALIVE_S = 60

# --- Dashboard -------------------------------------------------------
DASHBOARD_PORT = 8443
# Every interface, so that the phone reaches the dashboard through the
# phone's connection sharing (firewall limited to that network: TO VERIFY).
DASHBOARD_HOST = "0.0.0.0"
TICK_S = 1                       # period of the server timers (images, stream)
TEMP_SETPOINT_KEY = "temp_setpoint_c"   # key in the settings table


class ConfigError(RuntimeError):
    """Missing or invalid configuration value."""


@dataclass(frozen=True)
class Settings:
    """Secrets and machine-specific values read from Server/.env."""

    mqtt_host: str
    mqtt_port: int
    mqtt_username: str
    mqtt_password: str
    image_key: str
    dashboard_username: str
    dashboard_password_hash: str
    storage_secret: str
    https_certfile: Path | None
    https_keyfile: Path | None
    data_dir: Path

    @property
    def database_path(self) -> Path:
        return self.data_dir / "smarthouse.db"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def https_enabled(self) -> bool:
        return self.https_certfile is not None and self.https_keyfile is not None

    def __repr__(self) -> str:  # never print secrets in logs
        return (
            f"Settings(mqtt={self.mqtt_host}:{self.mqtt_port}, "
            f"user={self.mqtt_username}, https={self.https_enabled}, "
            f"data_dir={self.data_dir})"
        )


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is missing in {ENV_FILE}")
    return value


def _optional_path(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_file():
        raise ConfigError(f"{name}: file not found: {path}")
    return path


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """Read Server/.env (if present) and return the settings.

    Values already set in the process environment take precedence.
    """
    try:
        from dotenv import load_dotenv
    except ImportError as exc:  # pragma: no cover - checked at install
        raise ConfigError("python-dotenv is not installed") from exc
    load_dotenv(env_file, override=False)

    port_text = os.environ.get("MQTT_PORT", "1883").strip()
    try:
        mqtt_port = int(port_text)
    except ValueError as exc:
        raise ConfigError(f"MQTT_PORT is not a number: {port_text!r}") from exc

    certfile = _optional_path("HTTPS_CERTFILE")
    keyfile = _optional_path("HTTPS_KEYFILE")
    if (certfile is None) != (keyfile is None):
        raise ConfigError("HTTPS_CERTFILE and HTTPS_KEYFILE must be set together")

    data_dir = Path(os.environ.get("DATA_DIR", "data").strip() or "data")
    if not data_dir.is_absolute():
        data_dir = SERVER_DIR / data_dir

    return Settings(
        mqtt_host=os.environ.get("MQTT_HOST", "127.0.0.1").strip(),
        mqtt_port=mqtt_port,
        mqtt_username=_required("MQTT_USERNAME"),
        mqtt_password=_required("MQTT_PASSWORD"),
        image_key=_required("IMAGE_KEY"),
        dashboard_username=_required("DASHBOARD_USERNAME"),
        dashboard_password_hash=_required("DASHBOARD_PASSWORD_HASH"),
        storage_secret=_required("STORAGE_SECRET"),
        https_certfile=certfile,
        https_keyfile=keyfile,
        data_dir=data_dir,
    )
