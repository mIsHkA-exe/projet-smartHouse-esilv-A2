"""Tests of smarthouse.mqtt_link and smarthouse.state, without a broker.

The paho callbacks are called directly with fake messages.
Run from Server/:  python -m unittest discover -s tests -v
"""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import paho.mqtt.client as mqtt

from smarthouse import config
from smarthouse import contract as c
from smarthouse.mqtt_link import MqttLink, Router
from smarthouse.state import SharedState
from smarthouse.storage import Storage

T0 = 1_795_000_000_000

SUCCESS = SimpleNamespace(is_failure=False)
REFUSED = SimpleNamespace(is_failure=True)


def fake_settings(data_dir: Path) -> config.Settings:
    # Placeholders only: never real credentials in tests.
    return config.Settings(
        mqtt_host="127.0.0.1", mqtt_port=1883,
        mqtt_username="user-example", mqtt_password="password-example",
        image_key="key-example", dashboard_username="admin-example",
        dashboard_password_hash="hash-example", storage_secret="secret-example",
        https_certfile=None, https_keyfile=None, data_dir=data_dir,
    )


def measurement(seq: int) -> bytes:
    return (f'{{"seq": {seq}, "temperature": 21.4, "humidite": 45.2,'
            f' "pression_pa": 100464, "gaz_ohm": 92250}}').encode()


def durations(since: int) -> bytes:
    return (f'{{"depuis": {since}, "buzzer": 0, "voyant_vert": {since},'
            f' "voyant_rouge": 0, "camera": 0}}').encode()


class LinkTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        data_dir = Path(self.tmp.name)
        self.db = Storage(data_dir / "smarthouse.db")
        self.state = SharedState()
        self.router = Router(self.db, self.state)
        self.link = MqttLink(fake_settings(data_dir), self.router, self.state)
        self.at = T0

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def receive(self, topic: str, payload: bytes) -> None:
        """Simulate the reception of one message by the paho thread."""
        self.at += 1000
        with mock.patch("smarthouse.mqtt_link.now_ms", return_value=self.at):
            self.link._on_message(self.link.client, None,
                                  SimpleNamespace(topic=topic, payload=payload))


class ClientTest(LinkTestCase):
    def test_client_settings(self):
        self.assertEqual(self.link.client._client_id, config.MQTT_CLIENT_ID.encode())
        self.assertEqual(self.link.client._protocol, mqtt.MQTTv311)

    def test_subscribes_on_each_connection(self):
        client = mock.Mock()
        for _ in range(2):  # first connection, then a reconnection
            self.link._on_connect(client, None, {}, SUCCESS, None)
        client.subscribe.assert_called_with("smarthouse/carte/#", qos=1)
        self.assertEqual(client.subscribe.call_count, 2)
        self.assertTrue(self.state.snapshot().broker_connected)

    def test_refused_connection(self):
        client = mock.Mock()
        with self.assertLogs("smarthouse.mqtt_link", "WARNING"):
            self.link._on_connect(client, None, {}, REFUSED, None)
        client.subscribe.assert_not_called()
        self.assertFalse(self.state.snapshot().broker_connected)

    def test_disconnect(self):
        self.link._on_connect(mock.Mock(), None, {}, SUCCESS, None)
        with self.assertLogs("smarthouse.mqtt_link", "WARNING"):
            self.link._on_disconnect(mock.Mock(), None, {}, SUCCESS, None)
        self.assertFalse(self.state.snapshot().broker_connected)

    def test_publish_command(self):
        self.link.client = mock.Mock()
        self.link.client.is_connected.return_value = True
        self.link.client.publish.return_value = SimpleNamespace(rc=mqtt.MQTT_ERR_SUCCESS)
        self.assertTrue(self.link.publish_command(b"REARMER 17"))
        self.link.client.publish.assert_called_once_with(
            "smarthouse/serveur/commande", b"REARMER 17", qos=1, retain=False)

    def test_publish_refused_when_disconnected(self):
        self.link.client = mock.Mock()
        self.link.client.is_connected.return_value = False
        self.assertFalse(self.link.publish_command(b"REARMER 17"))
        self.link.client.publish.assert_not_called()


class RoutingTest(LinkTestCase):
    def test_invalid_message_ignored_and_logged(self):
        with self.assertLogs("smarthouse.mqtt_link", "WARNING") as logs:
            self.receive(c.TOPIC_MEASUREMENTS,
                         b'{"seq": 1, "temperature": 21.4, "humidite": 45.2,'
                         b' "pression": 1013.2, "gaz": 12}')   # v0.8 message
        self.assertIsNone(self.db.latest_measurement())
        self.assertIn(c.TOPIC_MEASUREMENTS, logs.output[0])

    def test_image_content_never_logged(self):
        secret = b"\xff\xd8PRIVATE-IMAGE-DATA" * 100   # 1900 bytes > 1024: rejected
        with self.assertLogs("smarthouse.mqtt_link", "WARNING") as logs:
            self.receive("smarthouse/carte/image/3/0", secret)
        self.assertNotIn("PRIVATE", "".join(logs.output))

    def test_measurements_and_gas_warmup(self):
        self.receive(c.TOPIC_MEASUREMENTS, measurement(39))
        self.assertEqual(self.db.latest_measurement()["gas_valid"], 0)
        self.receive(c.TOPIC_MEASUREMENTS, measurement(40))
        self.assertEqual(self.db.latest_measurement()["gas_valid"], 1)

    def test_seq_gap_accepted(self):
        self.receive(c.TOPIC_MEASUREMENTS, measurement(10))
        self.receive(c.TOPIC_MEASUREMENTS, measurement(14))   # 3 lost (QoS 0)
        self.assertEqual(self.db.latest_measurement()["seq"], 14)
        self.assertIsNone(self.state.snapshot().restart_detected_at)
        self.assertEqual(self.db.open_alerts(), [])

    def test_restart_detected_by_seq(self):
        self.receive(c.TOPIC_MEASUREMENTS, measurement(120))
        self.receive(c.TOPIC_MEASUREMENTS, measurement(0))
        snap = self.state.snapshot()
        self.assertEqual(snap.restart_detected_at, self.at)
        # Gas warm-up starts again after a restart.
        self.assertEqual(self.db.latest_measurement()["gas_valid"], 0)

    def test_restart_detected_by_durations(self):
        self.receive(c.TOPIC_DURATIONS, durations(3_600_000))
        self.assertIsNone(self.state.snapshot().restart_detected_at)
        self.receive(c.TOPIC_DURATIONS, durations(60_000))
        self.assertEqual(self.state.snapshot().restart_detected_at, self.at)
        self.assertEqual(len(self.db.durations_between(T0, self.at)), 2)

    def test_connection_history_and_no_alert(self):
        self.receive(c.TOPIC_CONNECTION, b'{"en_ligne": true}')
        self.receive(c.TOPIC_CONNECTION, b'{"en_ligne": true}')    # retained again
        self.receive(c.TOPIC_CONNECTION, b'{"en_ligne": false}')   # last will
        snap = self.state.snapshot()
        self.assertFalse(snap.board_online)
        self.assertEqual(snap.board_changed_at, self.at)
        self.assertEqual(self.db.latest_connection()["online"], 0)
        rows = self.db._rows("SELECT online FROM connections ORDER BY id")
        self.assertEqual([r["online"] for r in rows], [1, 0])
        self.assertEqual(self.db.open_alerts(), [])   # offline is not an alert

    def test_state(self):
        payload = b'{"alarme": "intrusion", "buzzer": false, "voyant": "rouge", "diffusion": true}'
        self.receive(c.TOPIC_STATE, payload)
        self.receive(c.TOPIC_STATE, payload)   # retained again: not stored twice
        snap = self.state.snapshot()
        self.assertEqual((snap.alarm, snap.status_light, snap.streaming),
                         (c.Alarm.INTRUSION, c.StatusLight.RED, True))
        rows = self.db._rows("SELECT * FROM states")
        self.assertEqual(len(rows), 1)

    def test_intrusion_alert_rearm_status_light(self):
        """Section 12: red blinking from the detection, green after REARMER."""
        for alarm, light in (("latent", "vert"), ("intrusion", "rouge"),
                             ("alerte", "rouge"), ("latent", "vert")):
            self.receive(c.TOPIC_STATE, (f'{{"alarme": "{alarm}", "buzzer": false,'
                                         f' "voyant": "{light}", "diffusion": false}}').encode())
        rows = self.db._rows("SELECT alarm, status_light FROM states ORDER BY id")
        self.assertEqual([tuple(r) for r in rows],
                         [("latent", "green"), ("intrusion", "red"),
                          ("alerte", "red"), ("latent", "green")])
        self.assertEqual(self.state.snapshot().status_light, c.StatusLight.GREEN)

    def test_plausible_event_notifies(self):
        self.receive(c.TOPIC_EVENT, b'{"seq": 5, "type": "intrusion", "distance_cm": 8.4}')
        self.assertEqual(self.db.recent_events()[0]["plausible"], 1)
        self.assertEqual(self.state.snapshot().intrusion_pending_at, self.at)
        self.state.clear_intrusion_pending()
        self.assertIsNone(self.state.snapshot().intrusion_pending_at)

    def test_implausible_events_stored_without_notification(self):
        for distance in ("3.7", "390"):
            with self.assertLogs("smarthouse.mqtt_link", "WARNING"):
                self.receive(c.TOPIC_EVENT,
                             f'{{"seq": 5, "type": "intrusion", "distance_cm": {distance}}}'.encode())
        self.assertEqual([e["plausible"] for e in self.db.recent_events()], [0, 0])
        self.assertIsNone(self.state.snapshot().intrusion_pending_at)

    def test_listeners(self):
        acks, images = [], []
        self.router.add_listener(c.AckMsg, lambda msg, at: acks.append((msg, at)))
        self.router.add_listener(c.ImageChunkMsg, lambda msg, at: images.append(msg))
        self.receive(c.TOPIC_ACK, b'{"id": 17, "cmd": "REARMER", "resultat": "ok"}')
        self.receive("smarthouse/carte/image/3/0", b"\xff\xd8" + b"x" * 100)
        self.assertEqual(acks, [(c.AckMsg(17, "REARMER", c.AckResult.OK), self.at - 1000)])
        self.assertEqual(images[0].index, 0)

    def test_faulty_listener_does_not_stop_routing(self):
        seen = []

        def broken(msg, at):
            raise RuntimeError("bug in a module")

        self.router.add_listener(c.MeasurementMsg, broken)
        self.router.add_listener(c.MeasurementMsg, lambda msg, at: seen.append(msg.seq))
        with self.assertLogs("smarthouse.mqtt_link", "ERROR"):
            self.receive(c.TOPIC_MEASUREMENTS, measurement(41))
        self.assertEqual(seen, [41])
        self.assertIsNotNone(self.db.latest_measurement())

    def test_storage_error_does_not_raise_in_paho_thread(self):
        with mock.patch.object(self.db, "add_measurement", side_effect=RuntimeError("disk")):
            with self.assertLogs("smarthouse.mqtt_link", "ERROR"):
                self.receive(c.TOPIC_MEASUREMENTS, measurement(1))   # must not raise


class SharedStateTest(unittest.TestCase):
    def test_snapshot_is_a_copy(self):
        state = SharedState()
        before = state.snapshot()
        state.set_board_online(True, T0)
        self.assertIsNone(before.board_online)
        self.assertTrue(state.snapshot().board_online)

    def test_threads(self):
        state = SharedState()

        def writer():
            for i in range(1000):
                state.note_seq(i, T0 + i)

        threads = [threading.Thread(target=writer) for _ in range(2)]
        for t in threads:
            t.start()
        for _ in range(1000):
            state.snapshot()
        for t in threads:
            t.join()
        self.assertEqual(state.snapshot().last_seq, 999)


if __name__ == "__main__":
    unittest.main()
