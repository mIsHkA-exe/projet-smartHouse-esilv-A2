"""Tests of smarthouse.energy (sections 6.9 and 12, contract v0.10).

Run from Server/:  python -m unittest discover -s tests -v
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smarthouse import config, energy
from smarthouse import contract as c
from smarthouse.storage import Storage

T0 = 1_795_000_000_000
HOUR = 3_600_000


def row(since, buzzer=0, green=0, red=0, camera=0):
    return {"since_ms": since, "buzzer_ms": buzzer, "light_green_ms": green,
            "light_red_ms": red, "camera_ms": camera}


def by_name(result):
    return {e.name: e for e in result.elements}


class TotalsTest(unittest.TestCase):
    def test_no_data(self):
        result = energy.estimate([])
        self.assertEqual((result.total_mwh, result.segments), (0.0, 0))

    def test_one_segment_uses_last_counters(self):
        totals = energy.total_durations([row(60_000, green=100), row(120_000, green=300)])
        self.assertEqual((totals.since_ms, totals.light_green_ms, totals.segments),
                         (120_000, 300, 1))

    def test_segments_after_restart(self):
        rows = [row(3_000_000, green=2_900_000, red=100_000, camera=500),
                row(3_600_000, green=3_400_000, red=200_000, camera=900),
                row(60_000, green=60_000, camera=0),          # restart: new segment
                row(120_000, green=100_000, red=20_000, camera=50)]
        totals = energy.total_durations(rows)
        self.assertEqual(totals.segments, 2)
        self.assertEqual(totals.since_ms, 3_600_000 + 120_000)
        self.assertEqual(totals.light_green_ms, 3_400_000 + 100_000)
        self.assertEqual(totals.light_red_ms, 200_000 + 20_000)
        self.assertEqual(totals.camera_ms, 900 + 50)


class EstimateTest(unittest.TestCase):
    def test_default_elements(self):
        # Status light currents not provided yet, buzzer not installed: not counted.
        result = energy.estimate([row(HOUR, buzzer=HOUR, green=HOUR // 2, red=HOUR // 2,
                                      camera=HOUR // 2)])
        elements = by_name(result)
        self.assertEqual(set(elements), {energy.CAMERA_CAPTURE, energy.CAMERA_IDLE,
                                         energy.WIFI_RX})
        self.assertEqual(set(result.excluded), {energy.LIGHT_GREEN, energy.LIGHT_RED,
                                                energy.BUZZER})
        # 5 V x mA x h
        self.assertAlmostEqual(elements[energy.CAMERA_CAPTURE].energy_mwh, 5.0 * 300 * 0.5)
        self.assertAlmostEqual(elements[energy.CAMERA_IDLE].energy_mwh, 5.0 * 20 * 0.5)
        self.assertAlmostEqual(elements[energy.WIFI_RX].energy_mwh, 5.0 * 88)
        self.assertAlmostEqual(result.total_mwh, 750 + 50 + 440)

    def test_status_light_red_counted_at_50_percent(self):
        rows = [row(HOUR, green=HOUR // 2, red=HOUR // 2)]
        with mock.patch.object(config, "CURRENT_LIGHT_GREEN_MA", 10.0), \
                mock.patch.object(config, "CURRENT_LIGHT_RED_MA", 10.0):
            result = energy.estimate(rows)
        elements = by_name(result)
        self.assertEqual(elements[energy.LIGHT_GREEN].duration_ms, HOUR // 2)
        self.assertEqual(elements[energy.LIGHT_RED].duration_ms, HOUR // 4)   # x 0.5
        self.assertAlmostEqual(elements[energy.LIGHT_GREEN].energy_mwh, 5.0 * 10 * 0.5)
        self.assertAlmostEqual(elements[energy.LIGHT_RED].energy_mwh, 5.0 * 10 * 0.25)
        self.assertNotIn(energy.LIGHT_RED, result.excluded)

    def test_buzzer_excluded_while_not_installed(self):
        rows = [row(HOUR, buzzer=HOUR)]
        self.assertIn(energy.BUZZER, energy.estimate(rows).excluded)
        with mock.patch.object(config, "BUZZER_INSTALLED", True):
            result = energy.estimate(rows)
        self.assertAlmostEqual(by_name(result)[energy.BUZZER].energy_mwh, 5.0 * 30)
        with mock.patch.object(config, "BUZZER_INSTALLED", True), \
                mock.patch.object(config, "CURRENT_L293D_MA", 10.0):
            result = energy.estimate(rows)
        self.assertAlmostEqual(by_name(result)[energy.BUZZER].energy_mwh, 5.0 * (30 + 10))

    def test_voltage_from_config(self):
        with mock.patch.object(config, "SUPPLY_VOLTAGE_V", 4.7):
            result = energy.estimate([row(HOUR)])
        self.assertEqual(result.voltage_v, 4.7)
        self.assertAlmostEqual(result.total_mwh, 4.7 * (88 + 20))


class DatabaseTest(unittest.TestCase):
    def test_estimate_from_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Storage(Path(tmp) / "smarthouse.db")
            for i, values in enumerate([(120_000, 0, 100_000, 20_000, 10),
                                        (60_000, 0, 60_000, 0, 5)]):       # restart
                db.add_durations(c.DurationsMsg(*values), T0 + i * 60_000)
            result = energy.estimate_between(db, T0, T0 + HOUR)
            db.close()
        self.assertEqual(result.segments, 2)
        self.assertEqual(by_name(result)[energy.WIFI_RX].duration_ms, 180_000)


if __name__ == "__main__":
    unittest.main()
