"""Tests of smarthouse.commands (acceptance criteria section 12, commands).

Run from Server/:  python -m unittest discover -s tests -v
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smarthouse import config
from smarthouse import contract as c
from smarthouse.commands import (
    SERVER_SENDER, CommandService, CommandStatus, CommandUnavailable, Unavailable,
    available_commands, command_status,
)
from smarthouse.contract import Alarm, Command
from smarthouse.mqtt_link import Router
from smarthouse.state import SharedState, Snapshot
from smarthouse.storage import DAY_MS, Storage

T0 = 1_795_000_000_000
USER = "admin-example"


class CommandsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "smarthouse.db"
        self.db = Storage(self.path)
        self.state = SharedState()
        self.router = Router(self.db, self.state)
        self.published = []
        self.publish_ok = True
        self.now = T0
        self.commands = CommandService(self.db, self.state, self.publish, lambda: self.now)
        self.commands.register(self.router)
        self.state.set_broker_connected(True, T0)
        self.state.set_board_online(True, T0)
        self.set_state(Alarm.LATENT)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def publish(self, payload: bytes) -> bool:
        if self.publish_ok:
            self.published.append(payload)
        return self.publish_ok

    def set_state(self, alarm, buzzer=False, streaming=False, at=None):
        self.router.handle(c.StateMsg(alarm, buzzer, c.StatusLight.GREEN if alarm is Alarm.LATENT
                                      else c.StatusLight.RED, streaming),
                           self.now if at is None else at)

    def ack(self, command_id, word, result=c.AckResult.OK):
        self.router.handle(c.AckMsg(command_id, word, result), self.now)


class SendTest(CommandsTestCase):
    def test_send_publishes_word_and_id(self):
        cid = self.commands.send(Command.REARM, USER)
        self.assertEqual(self.published, [f"REARMER {cid}".encode()])
        row = self.db.get_command(cid)
        self.assertEqual((row["word"], row["sent_by"], row["sent_at"]), ("REARMER", USER, T0))

    def test_ids_never_reused_after_purge_and_restart(self):
        first = self.commands.send(Command.GET_IMAGES, USER)
        self.db.purge(T0 + 31 * DAY_MS, retention_days=30)
        self.db.close()
        # Server restart: new Storage and CommandService on the same file.
        self.db = Storage(self.path)
        self.router = Router(self.db, self.state)
        service = CommandService(self.db, self.state, self.publish, lambda: self.now)
        second = service.send(Command.GET_IMAGES, USER)
        self.assertGreater(second, first)
        self.assertEqual(self.published[-1], f"OBTENIR {second}".encode())

    def test_refused_when_board_offline(self):
        self.state.set_board_online(False, T0)
        with self.assertRaises(CommandUnavailable) as ctx:
            self.commands.send(Command.ALERT, USER)
        self.assertEqual(ctx.exception.reason, Unavailable.BOARD_OFFLINE)
        self.assertEqual(self.published, [])
        self.assertEqual(self.db.recent_commands(), [])

    def test_refused_when_broker_disconnected(self):
        self.state.set_broker_connected(False, T0)
        with self.assertRaises(CommandUnavailable) as ctx:
            self.commands.send(Command.ALERT, USER)
        self.assertEqual(ctx.exception.reason, Unavailable.BROKER_DISCONNECTED)

    def test_publish_failure_recorded(self):
        self.publish_ok = False
        with self.assertLogs("smarthouse.commands", "WARNING"), \
                self.assertRaises(CommandUnavailable):
            self.commands.send(Command.ALERT, USER)
        row = self.db.recent_commands()[0]
        self.assertEqual(command_status(row, T0), CommandStatus.NOT_SENT)

    def test_intrusion_choice_clears_notification(self):
        self.state.set_intrusion_pending(T0)
        self.commands.send(Command.REARM, USER)   # not one of the three choices
        self.assertIsNotNone(self.state.snapshot().intrusion_pending_at)
        self.commands.send(Command.GET_IMAGES, USER)
        self.assertIsNone(self.state.snapshot().intrusion_pending_at)


class AckTest(CommandsTestCase):
    def test_first_ack_only(self):
        cid = self.commands.send(Command.REARM, USER)
        self.now += 300
        self.ack(cid, "REARMER", c.AckResult.OK)
        self.now += 300
        self.ack(cid, "REARMER", c.AckResult.REFUSED)   # duplicate (QoS 1)
        row = self.db.get_command(cid)
        self.assertEqual((row["result"], row["ack_at"]), ("ok", T0 + 300))
        self.assertEqual(command_status(row, self.now), CommandStatus.OK)

    def test_refused_ack(self):
        cid = self.commands.send(Command.REARM, USER)
        self.ack(cid, "REARMER", c.AckResult.REFUSED)
        self.assertEqual(command_status(self.db.get_command(cid), self.now),
                         CommandStatus.REFUSED)

    def test_ack_id_zero_or_unknown_logged(self):
        with self.assertLogs("smarthouse.commands", "WARNING") as logs:
            self.ack(0, "", c.AckResult.UNKNOWN)
            self.ack(999, "REARMER")
        self.assertIn("without a valid id", logs.output[0])
        self.assertIn("unknown command id 999", logs.output[1])

    def test_no_response_after_10_s(self):
        cid = self.commands.send(Command.ALERT, USER)
        row = self.db.get_command(cid)
        timeout = config.COMMAND_ACK_TIMEOUT_S * 1000
        self.assertEqual(command_status(row, T0 + timeout - 1), CommandStatus.PENDING)
        self.assertEqual(command_status(row, T0 + timeout), CommandStatus.NO_RESPONSE)
        self.assertEqual(len(self.published), 1)   # no automatic resend
        # A late ack still counts.
        self.now = T0 + timeout + 5000
        self.ack(cid, "ALERTER")
        self.assertEqual(command_status(self.db.get_command(cid), self.now), CommandStatus.OK)


class StreamLimitTest(CommandsTestCase):
    def test_stop_after_60_s(self):
        self.set_state(Alarm.INTRUSION, streaming=True, at=T0)
        limit = T0 + config.STREAM_MAX_S * 1000
        self.commands.check_stream(limit - 1)
        self.assertEqual(self.published, [])
        self.commands.check_stream(limit)
        self.assertEqual(len(self.published), 1)
        self.assertTrue(self.published[0].startswith(b"ARRETER_DIFFUSION "))
        self.assertEqual(self.db.recent_commands()[0]["sent_by"], SERVER_SENDER)
        # Sent once only while the same stream goes on.
        self.commands.check_stream(limit + 5000)
        self.assertEqual(len(self.published), 1)

    def test_timer_restarts_with_a_new_stream(self):
        self.set_state(Alarm.INTRUSION, streaming=True, at=T0)
        self.set_state(Alarm.INTRUSION, streaming=True, at=T0 + 30_000)  # same stream
        self.set_state(Alarm.INTRUSION, streaming=False, at=T0 + 40_000)
        self.set_state(Alarm.INTRUSION, streaming=True, at=T0 + 50_000)  # new stream
        self.commands.check_stream(T0 + 60_000)
        self.assertEqual(self.published, [])
        self.commands.check_stream(T0 + 110_000)
        self.assertEqual(len(self.published), 1)

    def test_stopped_stream_needs_nothing(self):
        self.set_state(Alarm.LATENT, streaming=True, at=T0)
        self.set_state(Alarm.LATENT, streaming=False, at=T0 + 20_000)
        self.commands.check_stream(T0 + 120_000)
        self.assertEqual(self.published, [])

    def test_retry_when_board_offline(self):
        self.set_state(Alarm.INTRUSION, streaming=True, at=T0)
        self.state.set_board_online(False, T0 + 1000)
        with self.assertLogs("smarthouse.commands", "WARNING"):
            self.commands.check_stream(T0 + 61_000)
        self.state.set_board_online(True, T0 + 62_000)
        self.commands.check_stream(T0 + 62_000)
        self.assertEqual(len(self.published), 1)


class AvailableCommandsTest(unittest.TestCase):
    def snap(self, alarm, buzzer=False, online=True, broker=True):
        return Snapshot(broker_connected=broker, board_online=online, alarm=alarm, buzzer=buzzer)

    def test_table_of_section_4_3(self):
        latent = available_commands(self.snap(Alarm.LATENT))
        self.assertEqual(latent, {Command.GET_IMAGES: True, Command.STOP_STREAM: True,
                                  Command.ALERT: True, Command.STOP_BUZZER: False,
                                  Command.REARM: False})
        intrusion = available_commands(self.snap(Alarm.INTRUSION))
        self.assertTrue(intrusion[Command.ALERT] and intrusion[Command.REARM])
        alert = available_commands(self.snap(Alarm.ALERT, buzzer=True))
        self.assertFalse(alert[Command.GET_IMAGES])   # refused while the buzzer sounds
        self.assertFalse(alert[Command.ALERT])        # without effect
        self.assertTrue(alert[Command.REARM])
        self.assertTrue(available_commands(self.snap(Alarm.ALERT))[Command.GET_IMAGES])

    def test_stop_buzzer_needs_installed_buzzer(self):
        self.assertFalse(available_commands(self.snap(Alarm.ALERT))[Command.STOP_BUZZER])
        with mock.patch.object(config, "BUZZER_INSTALLED", True):
            self.assertTrue(available_commands(self.snap(Alarm.ALERT))[Command.STOP_BUZZER])

    def test_all_disabled_when_unreachable(self):
        for snap in (self.snap(Alarm.INTRUSION, online=False),
                     self.snap(Alarm.INTRUSION, broker=False),
                     self.snap(None)):
            with self.subTest(snap=snap):
                self.assertFalse(any(available_commands(snap).values()))


if __name__ == "__main__":
    unittest.main()
