"""Tests of smarthouse.alerts (sections 6.3 and 12).

Run from Server/:  python -m unittest discover -s tests -v
"""

import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smarthouse import alerts, config
from smarthouse import contract as c
from smarthouse.mqtt_link import Router
from smarthouse.state import SharedState
from smarthouse.storage import ALERT_TEMPERATURE_HIGH as HIGH
from smarthouse.storage import ALERT_TEMPERATURE_LOW as LOW
from smarthouse.storage import Storage

T0 = 1_795_000_000_000


class StorageTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Storage(Path(self.tmp.name) / "smarthouse.db")
        self.at = T0

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()


class AlertTest(StorageTestCase):
    def setUp(self):
        super().setUp()
        # Alerts log a warning when they open: keep the test output clean.
        self.enterContext(mock.patch.object(alerts.log, "handlers", [logging.NullHandler()]))
        self.enterContext(mock.patch.object(alerts.log, "propagate", False))
        self.router = Router(self.db, SharedState())
        self.service = alerts.AlertService(self.db)
        self.service.register(self.router)
        self.seq = 0

    def measure(self, temperature: float) -> None:
        self.seq += 1
        self.at += 15_000
        self.router.handle(c.MeasurementMsg(self.seq, temperature, 45.0, 100_000, 50_000), self.at)

    def is_open(self, alert_type: str) -> bool:
        return self.db.current_alert(alert_type) is not None

    def test_high_exact_thresholds(self):
        self.measure(22.0)                 # S + 2: not above
        self.assertFalse(self.is_open(HIGH))
        self.measure(22.1)
        self.assertTrue(self.is_open(HIGH))
        self.measure(21.6)                 # inside the hysteresis: stays open
        self.assertTrue(self.is_open(HIGH))
        self.measure(21.5)                 # S + 1.5: closes
        self.assertFalse(self.is_open(HIGH))

    def test_low_exact_thresholds(self):
        self.measure(18.0)
        self.assertFalse(self.is_open(LOW))
        self.measure(17.9)
        self.assertTrue(self.is_open(LOW))
        self.measure(18.4)
        self.assertTrue(self.is_open(LOW))
        self.measure(18.5)
        self.assertFalse(self.is_open(LOW))

    def test_open_alert_not_reopened(self):
        self.measure(25.0)
        first = self.db.current_alert(HIGH)["id"]
        self.measure(26.0)
        self.assertEqual(self.db.current_alert(HIGH)["id"], first)
        self.assertEqual(len(self.db.open_alerts()), 1)

    def test_setpoint_change_applies_at_next_measurement(self):
        self.measure(23.0)
        self.assertTrue(self.is_open(HIGH))
        alerts.set_setpoint(self.db, 22.0, "admin-example", self.at)
        self.assertTrue(self.is_open(HIGH))           # nothing until the next measure
        self.measure(23.0)                            # 23 <= 22 + 1.5: closes
        self.assertFalse(self.is_open(HIGH))
        self.assertEqual(self.db._row("SELECT updated_by FROM settings")[0], "admin-example")

    def test_setpoint_change_switches_high_to_low(self):
        self.measure(23.0)
        alerts.set_setpoint(self.db, 30.0, "admin-example", self.at)
        self.measure(23.0)
        self.assertFalse(self.is_open(HIGH))
        self.assertTrue(self.is_open(LOW))

    def test_temperature_offset(self):
        with mock.patch.object(config, "TEMP_OFFSET_C", 2.0):
            self.measure(24.0)            # corrected: 22.0, not above S + 2
            self.assertFalse(self.is_open(HIGH))
            self.measure(24.1)
            self.assertTrue(self.is_open(HIGH))

    def test_setpoint_default_and_validation(self):
        self.assertEqual(alerts.get_setpoint(self.db), 20.0)
        self.assertEqual(alerts.set_setpoint(self.db, 21.5, "admin-example", T0), 21.5)
        self.assertEqual(alerts.get_setpoint(self.db), 21.5)
        for value in (9.5, 30.5, 21.3, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                alerts.set_setpoint(self.db, value, "admin-example", T0)
        self.assertEqual(alerts.get_setpoint(self.db), 21.5)

    def test_corrupt_setpoint_falls_back_to_default(self):
        self.db.set_setting(config.TEMP_SETPOINT_KEY, "chaud", "admin-example", T0)
        with self.assertLogs("smarthouse.alerts", "WARNING"):
            self.assertEqual(alerts.get_setpoint(self.db), config.TEMP_SETPOINT_DEFAULT_C)


if __name__ == "__main__":
    unittest.main()
