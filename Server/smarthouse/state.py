"""Small state shared between the MQTT thread and the dashboard.

The MQTT thread never calls NiceGUI: it updates this object, and the
dashboard reads a snapshot of it with a ui.timer (every 1 to 2 s).
Everything that must survive a server restart lives in SQLite instead.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace

from .contract import Alarm, StateMsg, StatusLight


@dataclass(frozen=True)
class Snapshot:
    """Read-only copy of the shared state at one instant."""

    broker_connected: bool = False
    broker_changed_at: int | None = None     # ms UTC
    board_online: bool | None = None         # None = no message yet
    board_changed_at: int | None = None      # ms UTC (retained message: reception time)
    alarm: Alarm | None = None
    buzzer: bool = False
    status_light: StatusLight | None = None
    streaming: bool = False
    restart_detected_at: int | None = None   # last board restart (section 6.7)
    last_seq: int | None = None              # last measurement seq
    last_since_ms: int | None = None         # last "depuis" of the durations
    intrusion_pending_at: int | None = None  # plausible intrusion waiting for an action


class SharedState:
    """Thread-safe holder of a Snapshot (every change goes through the lock)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot = Snapshot()

    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snapshot

    def _update(self, **changes) -> None:
        with self._lock:
            self._snapshot = replace(self._snapshot, **changes)

    # --- broker link ------------------------------------------------------
    def set_broker_connected(self, connected: bool, at: int) -> None:
        self._update(broker_connected=connected, broker_changed_at=at)

    # --- board ----------------------------------------------------------
    def set_board_online(self, online: bool, at: int) -> None:
        with self._lock:
            if self._snapshot.board_online != online:
                self._snapshot = replace(self._snapshot, board_online=online,
                                         board_changed_at=at)

    def set_board_state(self, msg: StateMsg) -> None:
        self._update(alarm=msg.alarm, buzzer=msg.buzzer,
                     status_light=msg.status_light,
                     streaming=msg.streaming)

    def note_seq(self, seq: int, at: int) -> bool:
        """Record a measurement seq; return True if it reveals a board restart."""
        with self._lock:
            previous = self._snapshot.last_seq
            restarted = previous is not None and seq < previous
            self._snapshot = replace(
                self._snapshot, last_seq=seq,
                restart_detected_at=at if restarted else self._snapshot.restart_detected_at,
            )
        return restarted

    def note_since(self, since_ms: int, at: int) -> bool:
        """Record a durations 'depuis'; return True if it reveals a board restart."""
        with self._lock:
            previous = self._snapshot.last_since_ms
            restarted = previous is not None and since_ms < previous
            self._snapshot = replace(
                self._snapshot, last_since_ms=since_ms,
                restart_detected_at=at if restarted else self._snapshot.restart_detected_at,
            )
        return restarted

    # --- intrusion notification ------------------------------------------
    def set_intrusion_pending(self, at: int) -> None:
        self._update(intrusion_pending_at=at)

    def clear_intrusion_pending(self) -> None:
        """Called by the dashboard once the user has chosen an action."""
        self._update(intrusion_pending_at=None)
