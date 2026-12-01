"""Tests of main.py: assembly and periodic tasks (no broker, no NiceGUI).

Run from Server/:  python -m unittest discover -s tests -v
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import paho.mqtt.client as mqtt
from cryptography.fernet import Fernet

import main
from smarthouse import config
from smarthouse import contract as c
from smarthouse.config import ConfigError
from smarthouse.storage import DAY_MS

T0 = 1_795_000_000_000


def fake_settings(data_dir: Path, **changes) -> config.Settings:
    values = dict(   # placeholders only: never real credentials in tests
        mqtt_host="127.0.0.1", mqtt_port=1883, mqtt_username="user-example",
        mqtt_password="password-example", image_key=Fernet.generate_key().decode(),
        dashboard_username="admin-example", dashboard_password_hash="hash-example",
        storage_secret="secret-example", https_certfile=None, https_keyfile=None,
        data_dir=data_dir,
    )
    values.update(changes)
    return config.Settings(**values)


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = fake_settings(Path(self.tmp.name))
        self.server = main.build_server(self.settings)
        # No network: the paho client is replaced by a mock.
        self.server.link.client = mock.Mock()
        self.server.link.client.is_connected.return_value = True
        self.server.link.client.publish.return_value = SimpleNamespace(rc=mqtt.MQTT_ERR_SUCCESS)
        self.server.state.set_broker_connected(True, T0)

    def tearDown(self):
        self.server.storage.close()
        self.tmp.cleanup()

    def published(self):
        return [call.args[1] for call in self.server.link.client.publish.call_args_list]


class AssemblyTest(ServerTestCase):
    def test_database_in_data_dir(self):
        self.assertTrue((Path(self.tmp.name) / "smarthouse.db").is_file())

    def test_listeners_connected(self):
        router = self.server.router
        router.handle(c.ConnectionMsg(True), T0)
        cid = self.server.commands.send(c.Command.REARM, "admin-example")
        self.assertEqual(self.published(), [f"REARMER {cid}".encode()])
        router.handle(c.AckMsg(cid, "REARMER", c.AckResult.OK), T0)          # commands.py
        self.assertEqual(self.server.storage.get_command(cid)["result"], "ok")
        with self.assertLogs("smarthouse.alerts", "WARNING"):              # alerts.py
            router.handle(c.MeasurementMsg(1, 30.0, 45.0, 100_000, 50_000), T0)
        self.assertEqual(len(self.server.storage.open_alerts()), 1)
        router.handle(c.ImageAnnounceMsg(1, 4, 1), T0)                       # images.py
        router.handle(c.ImageChunkMsg(1, 0, b"\xff\xd8\xff\xd9"), T0)
        self.assertEqual(self.server.images.live_image().jpeg, b"\xff\xd8\xff\xd9")

    def test_invalid_image_key_stops_the_server(self):
        with self.assertRaises(ConfigError):
            main.build_server(fake_settings(Path(self.tmp.name), image_key="key-example"))


class TickTest(ServerTestCase):
    def test_purge_at_first_tick_then_daily(self):
        storage = self.server.storage
        storage.add_connection(True, T0 - 31 * DAY_MS)        # older than 30 days
        with self.assertLogs("smarthouse.main", "INFO"):
            main.tick(self.server, T0)
        self.assertIsNone(storage.latest_connection())
        self.assertEqual(self.server.last_purge, T0)
        storage.add_connection(True, T0 - 31 * DAY_MS)
        main.tick(self.server, T0 + DAY_MS - 1)                # not yet a day
        self.assertIsNotNone(storage.latest_connection())
        with self.assertLogs("smarthouse.main", "INFO"):
            main.tick(self.server, T0 + DAY_MS)
        self.assertIsNone(storage.latest_connection())

    def test_stream_stopped_after_60_s(self):
        self.server.router.handle(c.ConnectionMsg(True), T0)
        self.server.router.handle(
            c.StateMsg(c.Alarm.INTRUSION, False, c.StatusLight.RED, True), T0)
        self.server.last_purge = T0
        main.tick(self.server, T0 + 59_000)
        self.assertEqual(self.published(), [])
        main.tick(self.server, T0 + 60_000)
        self.assertEqual(len(self.published()), 1)
        self.assertTrue(self.published()[0].startswith(b"ARRETER_DIFFUSION "))

    def test_incomplete_image_abandoned(self):
        self.server.router.handle(c.ImageAnnounceMsg(1, 2000, 2), T0)
        self.server.last_purge = T0
        with self.assertLogs("smarthouse.images", "INFO"):
            main.tick(self.server, T0 + config.IMAGE_ABANDON_S * 1000)
        self.server.router.handle(c.ImageChunkMsg(1, 0, b"\xff\xd8" + b"x" * 1022), T0 + 11_000)
        self.server.router.handle(c.ImageChunkMsg(1, 1, b"x" * 974 + b"\xff\xd9"), T0 + 11_000)
        self.assertIsNone(self.server.images.live_image())

    def test_failing_task_does_not_stop_the_others(self):
        self.server.last_purge = T0
        with mock.patch.object(self.server.images, "check_timeouts",
                               side_effect=RuntimeError("bug")), \
                mock.patch.object(self.server.commands, "check_stream") as check_stream, \
                self.assertLogs("smarthouse.main", "ERROR"):
            main.tick(self.server, T0)
        check_stream.assert_called_once_with(T0)

    def test_failing_purge_retried_next_day_only(self):
        with mock.patch.object(self.server.storage, "purge", side_effect=RuntimeError("disk")), \
                self.assertLogs("smarthouse.main", "ERROR"):
            main.tick(self.server, T0)
        self.assertEqual(self.server.last_purge, T0)


class RunOptionsTest(unittest.TestCase):
    def test_http_without_certificate(self):
        options = main.run_options(fake_settings(Path("data")))
        self.assertNotIn("ssl_certfile", options)
        self.assertEqual((options["port"], options["reload"]), (8443, False))
        self.assertEqual(options["storage_secret"], "secret-example")

    def test_https_with_certificate(self):
        settings = fake_settings(Path("data"), https_certfile=Path("cert.pem"),
                                 https_keyfile=Path("key.pem"))
        options = main.run_options(settings)
        self.assertEqual((options["ssl_certfile"], options["ssl_keyfile"]),
                         ("cert.pem", "key.pem"))


class MainTest(unittest.TestCase):
    def test_missing_secret_stops_with_clear_message(self):
        err = io.StringIO()
        with mock.patch.object(config, "load_settings",
                               side_effect=ConfigError("MQTT_PASSWORD is missing in .env")), \
                mock.patch.object(main, "configure_logging"), \
                contextlib.redirect_stderr(err):
            self.assertEqual(main.main(), 1)
        self.assertIn("MQTT_PASSWORD", err.getvalue())


if __name__ == "__main__":
    unittest.main()
