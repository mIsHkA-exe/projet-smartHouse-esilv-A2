"""Commands to the board and their acknowledgements (sections 4.3 and 6.8).

1. The board must be online (and the server connected to the broker).
2. The command row is created first: SQLite AUTOINCREMENT gives the id,
   never reused (otherwise the board would take it for a duplicate).
3. 'WORD ID' is published with QoS 1, never retained.
4. The acknowledgement is attached by its id; only the first one counts.
   An ack with id 0 or an unknown id is logged.
5. Without ack after COMMAND_ACK_TIMEOUT_S: shown "sans reponse".
   No automatic resend.

Streaming is limited to STREAM_MAX_S: when the board reports
streaming = true, the server starts a timer and sends ARRETER_DIFFUSION
itself (sent_by = "server") if streaming still goes on afterwards.

The board decides; available_commands() only tells the dashboard which
buttons are useless in the current state (to grey them).
"""

from __future__ import annotations

import logging
import threading
from enum import Enum
from typing import Callable

from . import config, contract
from .contract import AckMsg, Alarm, Command, StateMsg
from .state import SharedState, Snapshot
from .storage import Storage

log = logging.getLogger(__name__)

SERVER_SENDER = "server"          # sent_by of the automatic stream stop
RESULT_NOT_SENT = "not_sent"      # publication failed (broker lost meanwhile)


class Unavailable(str, Enum):
    """Why a command cannot be sent now."""

    BOARD_OFFLINE = "board_offline"
    BROKER_DISCONNECTED = "broker_disconnected"


class CommandUnavailable(RuntimeError):
    def __init__(self, reason: Unavailable) -> None:
        super().__init__(reason.value)
        self.reason = reason


class CommandStatus(str, Enum):
    """What the dashboard shows for one command."""

    PENDING = "pending"            # sent, waiting for the ack
    NO_RESPONSE = "no_response"    # no ack after COMMAND_ACK_TIMEOUT_S
    NOT_SENT = "not_sent"
    OK = "ok"
    REFUSED = "refused"
    UNKNOWN = "unknown"


_ACK_STATUS = {
    contract.AckResult.OK.value: CommandStatus.OK,
    contract.AckResult.REFUSED.value: CommandStatus.REFUSED,
    contract.AckResult.UNKNOWN.value: CommandStatus.UNKNOWN,
    RESULT_NOT_SENT: CommandStatus.NOT_SENT,
}

# Commands that answer the intrusion notification (section 6.4).
_INTRUSION_CHOICES = (Command.GET_IMAGES, Command.STOP_STREAM, Command.ALERT)


def command_status(row, now: int) -> CommandStatus:
    """Status of one row of the commands table."""
    if row["result"] is not None:
        return _ACK_STATUS.get(row["result"], CommandStatus.UNKNOWN)
    if now - row["sent_at"] >= config.COMMAND_ACK_TIMEOUT_S * 1000:
        return CommandStatus.NO_RESPONSE
    return CommandStatus.PENDING


def unavailable_reason(snap: Snapshot) -> Unavailable | None:
    if not snap.broker_connected:
        return Unavailable.BROKER_DISCONNECTED
    if not snap.board_online:
        return Unavailable.BOARD_OFFLINE
    return None


def available_commands(snap: Snapshot) -> dict[Command, bool]:
    """Buttons to enable, per the table of section 4.3.

    Disabled: everything while the board is offline (or the server is cut
    from the broker) or its state is not known yet; otherwise the commands
    that would be refused or without effect. STOP_BUZZER stays disabled
    while the buzzer is not installed (the dashboard hides it).
    """
    if unavailable_reason(snap) is not None or snap.alarm is None:
        return {command: False for command in Command}
    alarm = snap.alarm
    return {
        Command.GET_IMAGES: not (alarm is Alarm.ALERT and snap.buzzer),
        Command.STOP_STREAM: True,
        Command.ALERT: alarm is not Alarm.ALERT,
        Command.STOP_BUZZER: config.BUZZER_INSTALLED and alarm is Alarm.ALERT,
        Command.REARM: alarm is not Alarm.LATENT,
    }


class CommandService:
    def __init__(self, storage: Storage, state: SharedState,
                 publish: Callable[[bytes], bool], clock: Callable[[], int]) -> None:
        self.storage = storage
        self.state = state
        self._publish = publish          # MqttLink.publish_command
        self._clock = clock
        self._lock = threading.Lock()
        self._streaming_since: int | None = None
        self._stream_stop_sent = False

    def register(self, router) -> None:
        router.add_listener(AckMsg, self.on_ack)
        router.add_listener(StateMsg, self.on_state)

    # --- sending (dashboard or timers) ----------------------------------------
    def send(self, command: Command, sent_by: str) -> int:
        """Send one command and return its id.

        Raises CommandUnavailable if the board is offline or the server is
        not connected to the broker (a command to an absent board is lost).
        """
        reason = unavailable_reason(self.state.snapshot())
        if reason is not None:
            raise CommandUnavailable(reason)
        at = self._clock()
        command_id = self.storage.create_command(command.value, sent_by, at)
        if self._publish(contract.format_command(command, command_id)):
            log.info("command %s %s sent by %s", command.value, command_id, sent_by)
        else:
            self.storage.set_command_result(command_id, RESULT_NOT_SENT, at)
            log.warning("command %s %s not sent: broker unavailable", command.value, command_id)
            raise CommandUnavailable(Unavailable.BROKER_DISCONNECTED)
        if sent_by != SERVER_SENDER and command in _INTRUSION_CHOICES:
            self.state.clear_intrusion_pending()
        return command_id

    # --- acknowledgements (MQTT thread) ---------------------------------------
    def on_ack(self, msg: AckMsg, at: int) -> None:
        if msg.id == 0:
            log.warning("ack without a valid id: cmd %r, result %s", msg.command, msg.result.value)
            return
        if self.storage.set_command_result(msg.id, msg.result.value, at):
            row = self.storage.get_command(msg.id)
            if row["word"] != msg.command:
                log.warning("ack %s for %r, but %r was sent", msg.id, msg.command, row["word"])
            return
        if self.storage.get_command(msg.id) is None:
            log.warning("ack for an unknown command id %s (%r)", msg.id, msg.command)
        else:
            log.debug("duplicate ack for command %s ignored", msg.id)

    # --- streaming limit -------------------------------------------------------
    def on_state(self, msg: StateMsg, at: int) -> None:
        with self._lock:
            if not msg.streaming:
                self._streaming_since = None
                self._stream_stop_sent = False
            elif self._streaming_since is None:
                self._streaming_since = at

    def check_stream(self, now: int) -> None:
        """Called periodically: stop a stream that lasts too long (once)."""
        with self._lock:
            since = self._streaming_since
            if (since is None or self._stream_stop_sent
                    or now - since < config.STREAM_MAX_S * 1000):
                return
            self._stream_stop_sent = True
        try:
            self.send(Command.STOP_STREAM, SERVER_SENDER)
        except CommandUnavailable as exc:
            log.warning("automatic stream stop not sent: %s", exc.reason.value)
            with self._lock:
                self._stream_stop_sent = False   # retry at the next check
