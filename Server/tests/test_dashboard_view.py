"""Tests of smarthouse.dashboard.view (display rules of section 7).

Run from Server/:  python -m unittest discover -s tests -v
"""

import unittest
from datetime import datetime, timezone
from unittest import mock

from smarthouse import config
from smarthouse.commands import CommandStatus, Unavailable
from smarthouse.contract import Command
from smarthouse.dashboard import view
from smarthouse.energy import EnergyEstimate, ElementEnergy


def utc_ms(*args) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp() * 1000)


class ParisTimeTest(unittest.TestCase):
    def test_winter_and_summer(self):
        self.assertEqual(view.format_time(utc_ms(2026, 1, 15, 12, 0)), "13:00")
        self.assertEqual(view.format_time(utc_ms(2026, 7, 1, 12, 0)), "14:00")
        self.assertEqual(view.format_datetime(utc_ms(2026, 11, 25, 23, 30)), "26/11 00:30")

    def test_summer_time_changes_2026(self):
        # Last Sunday of March 2026: 29/03; of October 2026: 25/10 (01:00 UTC).
        self.assertEqual(view.format_time(utc_ms(2026, 3, 29, 0, 59)), "01:59")
        self.assertEqual(view.format_time(utc_ms(2026, 3, 29, 1, 0)), "03:00")
        self.assertEqual(view.format_time(utc_ms(2026, 10, 25, 0, 59)), "02:59")
        self.assertEqual(view.format_time(utc_ms(2026, 10, 25, 1, 0)), "02:00")

    def test_last_sunday(self):
        self.assertEqual(view._last_sunday(2026, 3), 29)
        self.assertEqual(view._last_sunday(2026, 10), 25)
        self.assertEqual(view._last_sunday(2027, 3), 28)
        self.assertEqual(view._last_sunday(2026, 12), 27)


class TextsTest(unittest.TestCase):
    NOW = utc_ms(2026, 11, 25, 10, 0)

    def test_board_and_broker(self):
        self.assertEqual(view.board_text(True, self.NOW), "Carte en ligne")
        self.assertEqual(view.board_text(False, self.NOW), "Carte hors ligne depuis 11:00")
        self.assertIn("inconnu", view.board_text(None, None))
        self.assertEqual(view.broker_text(False), "Serveur déconnecté du broker")
        self.assertEqual(view.restart_text(self.NOW), "Redémarrage détecté à 11:00")
        self.assertIsNone(view.restart_text(None))

    def test_units(self):
        self.assertEqual(view.pressure_text(100464), "1004.6 hPa")
        self.assertEqual(view.gas_text(92300, 50, True), "92.3 kΩ")
        self.assertEqual(view.temperature_text(21.44), "21.4 °C")
        with mock.patch.object(config, "TEMP_OFFSET_C", 2.0):
            self.assertEqual(view.temperature_text(23.4), "21.4 °C")

    def test_gas_warmup(self):
        self.assertEqual(view.gas_text(9500, 0, False),
                         "Gaz : chauffe en cours (encore 10 min)")      # (40 - 0) x 15 s
        self.assertEqual(view.gas_text(15800, 39, False),
                         "Gaz : chauffe en cours (encore 1 min)")       # 15 s left

    def test_stale_measurement(self):
        limit = config.STALE_MEASUREMENT_S * 1000
        self.assertEqual(view.measurement_age_text(self.NOW - limit, self.NOW),
                         "dernière mesure à 10:59")
        self.assertEqual(view.measurement_age_text(self.NOW - limit - 1, self.NOW),
                         "dernière mesure il y a 1 min")
        self.assertEqual(view.measurement_age_text(self.NOW - 10 * 60_000, self.NOW),
                         "dernière mesure il y a 10 min")

    def test_every_label_exists(self):
        self.assertEqual(set(view.COMMAND_LABELS), set(Command))
        self.assertEqual(set(view.STATUS_LABELS), set(CommandStatus))
        self.assertEqual(set(view.UNAVAILABLE_MESSAGES), set(Unavailable))
        self.assertEqual(view.STATUS_LABELS[CommandStatus.NO_RESPONSE], "sans réponse")
        self.assertEqual(view.UNAVAILABLE_MESSAGES[Unavailable.BOARD_OFFLINE],
                         "Commande impossible, carte hors ligne")

    def test_energy(self):
        estimate = EnergyEstimate(5.0, (ElementEnergy("wifi_rx", 88.0, 3_600_000, 440.0),),
                                  ("light_green", "light_red", "buzzer"), 440.0, 1)
        self.assertEqual(view.energy_lines(estimate),
                         [("Module Wi-Fi, réception", "≈ 440.0 mWh (estimation, sans mesure)"),
                          ("Total", "≈ 440.0 mWh (estimation, sans mesure)")])
        self.assertIn("Voyant, vert", view.energy_excluded_text(estimate))
        self.assertIn("Buzzer", view.energy_excluded_text(estimate))


class ChartTest(unittest.TestCase):
    def test_downsample(self):
        start, end = 0, 30 * view.DAY_MS
        points = [(at, 20.0 + (at // 15_000) % 2) for at in range(start, end, 15_000)]
        result = view.downsample(points, start, end, buckets=300)
        self.assertLessEqual(len(result), 300)
        self.assertAlmostEqual(result[0][1], 20.5, places=1)

    def test_series_skip_invalid_gas(self):
        start = utc_ms(2026, 1, 15, 12, 0)
        rows = [{"received_at": start + i * 15_000, "temperature": 21.0, "humidity": 50.0,
                 "pressure_pa": 100_000, "gas_ohm": 50_000, "gas_valid": int(i >= 2)}
                for i in range(4)]
        series = view.chart_series(rows, start, start + 60_000)
        self.assertEqual(sum(1 for _ in series["temperature"]), 4)
        self.assertEqual(len(series["gas"]), 2)
        self.assertEqual(series["pressure"][0][1], 1000.0)
        self.assertEqual(series["gas"][0][1], 50.0)
        # Paris time axis (winter: +1 h).
        self.assertEqual(series["temperature"][0][0], start + view.HOUR_MS)

    def test_temperature_band(self):
        options = view.chart_options("Température", "°C", [], band=(18.0, 22.0))
        area = options["series"][0]["markArea"]["data"][0]
        self.assertEqual((area[0]["yAxis"], area[1]["yAxis"]), (18.0, 22.0))
        self.assertTrue(options["useUTC"])


if __name__ == "__main__":
    unittest.main()
