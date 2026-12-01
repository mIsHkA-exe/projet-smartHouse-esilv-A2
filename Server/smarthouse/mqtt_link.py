"""MQTT link: connection to the local broker, subscription, routing.

- paho-mqtt 2.x client, created with CallbackAPIVersion.VERSION2, running
  in its own thread (loop_start). paho reconnects by itself.
- The subscription is (re)made in on_connect, so it survives reconnections.
- Every message goes through contract.parse_board_message: a ContractError
  means the message is ignored, never stored, and one log line is written
  (topic + reason, never the content of an image).
- The Router stores the message, updates the shared state, then calls the
  listeners registered by the other modules (images, commands, alerts...).
- This thread never calls NiceGUI.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Callable

import paho.mqtt.client as mqtt

from . import config, contract
from .contract import (
    AckMsg, BoardMessage, ConnectionMsg, ContractError, DurationsMsg, EventMsg,
    ImageAnnounceMsg, ImageChunkMsg, MeasurementMsg, StateMsg,
)
from .state import SharedState
from .storage import Storage, now_ms

log = logging.getLogger(__name__)

RECONNECT_MIN_DELAY_S = 1
RECONNECT_MAX_DELAY_S = 30

Listener = Callable[[BoardMessage, int], None]


class Router:
    """Dispatch decoded board messages (called from the MQTT thread)."""

    def __init__(self, storage: Storage, state: SharedState) -> None:
        self.storage = storage
        self.state = state
        self._listeners: dict[type, list[Listener]] = defaultdict(list)

    def add_listener(self, message_type: type, listener: Listener) -> None:
        """Register listener(msg, received_at) for one message type."""
        self._listeners[message_type].append(listener)

    def handle(self, msg: BoardMessage, at: int) -> None:
        handler = {
            ConnectionMsg: self._connection,
            StateMsg: self._state,
            MeasurementMsg: self._measurement,
            DurationsMsg: self._durations,
            EventMsg: self._event,
            # Acks and images are handled by commands.py and images.py.
            AckMsg: None,
            ImageAnnounceMsg: None,
            ImageChunkMsg: None,
        }[type(msg)]
        if handler is not None:
            handler(msg, at)
        for listener in self._listeners[type(msg)]:
            try:
                listener(msg, at)
            except Exception:  # one faulty module must not stop the others
                log.exception("listener %s failed on %s", listener, type(msg).__name__)

    # --- one method per message type -------------------------------------
    def _connection(self, msg: ConnectionMsg, at: int) -> None:
        # Retained message: received again at each (re)connection of the
        # server. Only a change is stored in the history.
        latest = self.storage.latest_connection()
        if latest is None or bool(latest["online"]) != msg.online:
            self.storage.add_connection(msg.online, at)
        self.state.set_board_online(msg.online, at)
        log.info("board %s", "online" if msg.online else "offline")

    def _state(self, msg: StateMsg, at: int) -> None:
        latest = self.storage.latest_state()
        current = (msg.alarm.value, int(msg.buzzer), msg.status_light.name.lower(),
                   int(msg.streaming))
        if latest is None or tuple(latest[k] for k in
                                   ("alarm", "buzzer", "status_light", "streaming")) != current:
            self.storage.add_state(msg, at)
        self.state.set_board_state(msg)

    def _measurement(self, msg: MeasurementMsg, at: int) -> None:
        previous = self.state.snapshot().last_seq
        if self.state.note_seq(msg.seq, at):
            log.info("board restart detected (seq %s -> %s)", previous, msg.seq)
        elif previous is not None and msg.seq > previous + 1:
            # QoS 0: lost measurements are expected, no alert.
            log.debug("measurements lost: seq %s -> %s", previous, msg.seq)
        self.storage.add_measurement(msg, contract.is_gas_valid(msg.seq), at)

    def _durations(self, msg: DurationsMsg, at: int) -> None:
        previous = self.state.snapshot().last_since_ms
        if self.state.note_since(msg.since_ms, at):
            log.info("board restart detected (depuis %s -> %s)", previous, msg.since_ms)
        self.storage.add_durations(msg, at)

    def _event(self, msg: EventMsg, at: int) -> None:
        plausible = contract.is_distance_plausible(msg.distance_cm)
        self.storage.add_event(msg, plausible, at)
        if plausible:
            self.state.set_intrusion_pending(at)
        else:
            # Stored and shown "douteux", without notification.
            log.warning("implausible intrusion event: distance %.1f cm (seq %s)",
                        msg.distance_cm, msg.seq)


class MqttLink:
    """paho client of the server (account smarthouse-serveur)."""

    def __init__(self, settings: config.Settings, router: Router,
                 state: SharedState) -> None:
        self.settings = settings
        self.router = router
        self.state = state
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=config.MQTT_CLIENT_ID,
        )
        client.username_pw_set(settings.mqtt_username, settings.mqtt_password)
        client.reconnect_delay_set(RECONNECT_MIN_DELAY_S, RECONNECT_MAX_DELAY_S)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self.client = client

    # --- life cycle -------------------------------------------------------
    def start(self) -> None:
        """Connect in the background; paho retries until the broker answers."""
        self.client.connect_async(self.settings.mqtt_host, self.settings.mqtt_port,
                                  keepalive=config.MQTT_KEEPALIVE_S)
        self.client.loop_start()
        log.info("MQTT link starting (%s:%s)", self.settings.mqtt_host, self.settings.mqtt_port)

    def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()

    @property
    def connected(self) -> bool:
        return self.client.is_connected()

    # --- publication (callable from any thread) -----------------------------
    def publish_command(self, payload: bytes) -> bool:
        """Publish one command (QoS 1, never retained).

        Returns False if the server is not connected to the broker: the
        command is then not queued (it would be sent late, out of context).
        """
        if not self.client.is_connected():
            return False
        info = self.client.publish(contract.TOPIC_COMMAND, payload,
                                   qos=contract.COMMAND_QOS, retain=False)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    # --- paho callbacks (MQTT thread) -------------------------------------
    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.warning("broker refused the connection: %s", reason_code)
            self.state.set_broker_connected(False, now_ms())
            return
        client.subscribe(contract.SUBSCRIPTION, qos=contract.SUBSCRIPTION_QOS)
        self.state.set_broker_connected(True, now_ms())
        log.info("connected to the broker, subscribed to %s", contract.SUBSCRIPTION)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        self.state.set_broker_connected(False, now_ms())
        log.warning("disconnected from the broker (%s), paho will reconnect", reason_code)

    def _on_message(self, client, userdata, message) -> None:
        at = now_ms()
        try:
            msg = contract.parse_board_message(message.topic, message.payload)
        except ContractError as exc:
            log.warning("message rejected on %s: %s", message.topic, exc)
            return
        try:
            self.router.handle(msg, at)
        except Exception:  # an exception here would stop the paho thread
            log.exception("failed to handle a message on %s", message.topic)
