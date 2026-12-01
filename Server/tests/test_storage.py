"""Tests of smarthouse.storage on a temporary database.

Run from Server/:  python -m unittest discover -s tests -v
"""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from smarthouse import contract as c
from smarthouse import storage as s

T0 = 1_795_000_000_000   # fixed time (ms UTC) for reproducible tests


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "smarthouse.db"
        self.db = s.Storage(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_schema(self):
        self.assertTrue(self.path.is_file())
        expected = {"connections", "states", "measurements", "durations", "events",
                    "commands", "images", "settings", "alerts", "access_log"}
        self.assertTrue(expected <= set(self.db.tables()))
        conn = sqlite3.connect(self.path)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], s.SCHEMA_VERSION)
        conn.close()

    def test_reopen_keeps_data(self):
        self.db.add_connection(True, T0)
        self.db.close()
        again = s.Storage(self.path)
        self.assertEqual(again.latest_connection()["online"], 1)
        again.close()

    def test_newer_schema_refused(self):
        self.db.close()
        conn = sqlite3.connect(self.path)
        conn.execute(f"PRAGMA user_version = {s.SCHEMA_VERSION + 1}")
        conn.close()
        with self.assertRaises(RuntimeError):
            s.Storage(self.path)

    def test_v08_database_refused(self):
        """A database created with an old schema must be deleted (no migration)."""
        self.db.close()
        self.path.unlink()
        Path(str(self.path) + "-wal").unlink(missing_ok=True)
        Path(str(self.path) + "-shm").unlink(missing_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE measurements (id INTEGER PRIMARY KEY, pressure REAL, gas REAL)")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()
        with self.assertRaises(RuntimeError):
            s.Storage(self.path)

    def test_v09_database_refused(self):
        """A database with the v0.9 states table (red_led) must be deleted."""
        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE states (id INTEGER PRIMARY KEY, received_at INTEGER,"
                     " alarm TEXT, buzzer INTEGER, red_led INTEGER, streaming INTEGER)")
        conn.commit()
        conn.close()
        with self.assertRaises(RuntimeError):
            s.Storage(self.path)

    def test_status_light_check(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db._write("INSERT INTO states (received_at, alarm, buzzer, status_light,"
                           " streaming) VALUES (?, ?, ?, ?, ?)", (T0, "latent", 0, "vert", 0))

    def test_no_board_offline_alert(self):
        self.assertFalse(hasattr(s, "ALERT_BOARD_OFFLINE"))

    def test_board_messages(self):
        self.db.add_state(c.StateMsg(c.Alarm.INTRUSION, False, c.StatusLight.RED, True), T0)
        self.db.add_measurement(c.MeasurementMsg(21, 21.4, 45.2, 100464, 92250), True, T0)
        self.db.add_durations(c.DurationsMsg(60_000, 0, 58_800, 1200, 4500), T0)
        self.db.add_event(c.EventMsg(5, c.EventType.INTRUSION, 8.4), True, T0)
        self.db.add_event(c.EventMsg(6, c.EventType.INTRUSION, 3.7), False, T0 + 1)

        state = self.db.latest_state()
        self.assertEqual((state["alarm"], state["status_light"], state["streaming"]),
                         ("intrusion", "red", 1))
        durations = self.db.durations_between(T0, T0)[0]
        self.assertEqual((durations["light_green_ms"], durations["light_red_ms"]),
                         (58_800, 1200))
        meas = self.db.latest_measurement()
        self.assertEqual((meas["seq"], meas["gas_valid"]), (21, 1))
        self.assertEqual(len(self.db.durations_between(T0, T0)), 1)
        self.assertEqual((meas["pressure_pa"], meas["gas_ohm"]), (100464, 92250))
        self.assertIsInstance(meas["pressure_pa"], int)
        events = self.db.recent_events()
        self.assertEqual([(e["distance_cm"], e["plausible"]) for e in events],
                         [(3.7, 0), (8.4, 1)])

    def test_command_ids_never_reused(self):
        first = self.db.create_command("REARMER", "admin", T0)
        second = self.db.create_command("OBTENIR", "admin", T0)
        self.assertEqual(second, first + 1)
        # Even after a purge of every command, the counter goes on.
        self.db.purge(T0 + 31 * s.DAY_MS, retention_days=30)
        self.assertIsNone(self.db.get_command(second))
        third = self.db.create_command("ALERTER", "admin", T0 + 31 * s.DAY_MS)
        self.assertEqual(third, second + 1)

    def test_command_result_first_ack_only(self):
        cid = self.db.create_command("REARMER", "admin", T0)
        self.assertTrue(self.db.set_command_result(cid, "ok", T0 + 100))
        # Duplicate ack (QoS 1) is ignored.
        self.assertFalse(self.db.set_command_result(cid, "refuse", T0 + 200))
        row = self.db.get_command(cid)
        self.assertEqual((row["result"], row["ack_at"]), ("ok", T0 + 100))
        self.assertFalse(self.db.set_command_result(9999, "ok", T0))

    def test_settings_upsert(self):
        self.assertEqual(self.db.get_setting("temp_setpoint_c", "20.0"), "20.0")
        self.db.set_setting("temp_setpoint_c", "21.5", "admin", T0)
        self.db.set_setting("temp_setpoint_c", "19.0", "admin", T0 + 1)
        self.assertEqual(self.db.get_setting("temp_setpoint_c"), "19.0")

    def test_alerts_open_close(self):
        first = self.db.open_alert(s.ALERT_TEMPERATURE_HIGH, T0)
        self.assertEqual(self.db.open_alert(s.ALERT_TEMPERATURE_HIGH, T0 + 1), first)
        self.assertEqual(len(self.db.open_alerts()), 1)
        self.assertTrue(self.db.close_alert(s.ALERT_TEMPERATURE_HIGH, T0 + 2))
        self.assertFalse(self.db.close_alert(s.ALERT_TEMPERATURE_HIGH, T0 + 3))
        self.assertIsNone(self.db.current_alert(s.ALERT_TEMPERATURE_HIGH))

    def test_access_log(self):
        self.db.log_access("172.20.10.5", s.ACCESS_FAILURE, T0)
        self.db.log_access("172.20.10.5", s.ACCESS_FAILURE, T0 + 1000)
        self.db.log_access("172.20.10.5", s.ACCESS_SUCCESS, T0 + 2000)
        self.db.log_access("172.20.10.6", s.ACCESS_FAILURE, T0 + 2000)
        self.assertEqual(self.db.failures_since("172.20.10.5", T0), 2)
        self.assertEqual(self.db.failures_since("172.20.10.5", T0 + 500), 1)

    def test_images(self):
        self.db.add_image(3, 3192, 3150, "images/3.bin", T0, T0 + 7 * s.DAY_MS)
        self.assertEqual(self.db.expired_images(T0 + s.DAY_MS), [])
        expired = self.db.expired_images(T0 + 7 * s.DAY_MS)
        self.assertEqual(len(expired), 1)
        self.db.delete_image(expired[0]["id"])
        self.assertEqual(self.db.list_images(), [])

    def test_purge(self):
        old, recent = T0, T0 + 20 * s.DAY_MS
        now = T0 + 31 * s.DAY_MS
        for at in (old, recent):
            self.db.add_connection(True, at)
            self.db.log_access("x", s.ACCESS_SUCCESS, at)
        self.db.open_alert(s.ALERT_TEMPERATURE_HIGH, old)           # still open: kept
        self.db.open_alert(s.ALERT_TEMPERATURE_LOW, old)
        self.db.close_alert(s.ALERT_TEMPERATURE_LOW, old + 1)    # closed long ago: purged
        deleted = self.db.purge(now, retention_days=30)
        self.assertEqual(deleted["connections"], 1)
        self.assertEqual(deleted["access_log"], 1)
        self.assertEqual(deleted["alerts"], 1)
        self.assertIsNotNone(self.db.current_alert(s.ALERT_TEMPERATURE_HIGH))

    def test_threads(self):
        """MQTT thread writes while another thread reads (one connection each)."""
        errors = []

        def writer():
            try:
                for i in range(200):
                    self.db.add_measurement(c.MeasurementMsg(i, 20.0, 40.0, 100000, 10000),
                                            i >= 20, T0 + i)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                self.db.close()

        def reader():
            try:
                for _ in range(200):
                    self.db.latest_measurement()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                self.db.close()

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.db.measurements_between(T0, T0 + 1000)), 200)


if __name__ == "__main__":
    unittest.main()
