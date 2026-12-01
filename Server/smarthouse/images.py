"""Images: reassembly, check, encryption (contract v0.9 section 3.7).

- The board publishes an announce, then chunks 0 .. chunks-1, without resend.
- The server reassembles in chunk order. An image is abandoned if a chunk
  is missing: at the next announce, or at the latest IMAGE_ABANDON_S after
  its announce.
- Accepted only if it starts with FF D8 and contains FF D9; the data is cut
  after the first FF D9 (padding of the board). Never validated by size.
- Every accepted image is shown live (kept in memory only).
- Written to disk ONLY if the current alarm state is intrusion or alerte:
  encrypted with Fernet, data/images/<received_at>_<image_num>.enc, row in
  the images table, expires after IMAGE_RETENTION_DAYS. No JPEG is ever
  written in clear.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import config
from .config import ConfigError
from .contract import Alarm, ImageAnnounceMsg, ImageChunkMsg
from .state import SharedState
from .storage import DAY_MS, Storage

log = logging.getLogger(__name__)

JPEG_START = b"\xff\xd8"
JPEG_END = b"\xff\xd9"
KEPT_ALARMS = (Alarm.INTRUSION, Alarm.ALERT)


def extract_jpeg(data: bytes) -> bytes | None:
    """Return the JPEG cut after the first FF D9, or None if invalid."""
    if not data.startswith(JPEG_START):
        return None
    end = data.find(JPEG_END, len(JPEG_START))
    if end < 0:
        return None
    return data[: end + len(JPEG_END)]


@dataclass
class _Pending:
    image_num: int
    sent_size: int
    chunks: int
    announced_at: int
    parts: dict[int, bytes] = field(default_factory=dict)


@dataclass(frozen=True)
class LiveImage:
    """Last accepted image, for the live view of the dashboard."""

    image_num: int
    received_at: int
    jpeg: bytes


class ImageService:
    """Called by the MQTT thread (messages) and the main thread (timers)."""

    def __init__(self, storage: Storage, state: SharedState, images_dir: Path,
                 image_key: str) -> None:
        self.storage = storage
        self.state = state
        self.images_dir = Path(images_dir)
        try:
            self._fernet = Fernet(image_key)
        except (ValueError, TypeError) as exc:
            # Never put the key itself in the message.
            raise ConfigError("IMAGE_KEY is not a valid Fernet key") from exc
        self._lock = threading.Lock()
        self._pending: _Pending | None = None
        self._live: LiveImage | None = None

    def register(self, router) -> None:
        router.add_listener(ImageAnnounceMsg, self.on_announce)
        router.add_listener(ImageChunkMsg, self.on_chunk)

    # --- reception (MQTT thread) -------------------------------------------
    def on_announce(self, msg: ImageAnnounceMsg, at: int) -> None:
        with self._lock:
            if self._pending is not None:
                self._abandon("next announce")
            self._pending = _Pending(msg.image_num, msg.sent_size, msg.chunks, at)

    def on_chunk(self, msg: ImageChunkMsg, at: int) -> None:
        with self._lock:
            self._check_timeout(at)
            pending = self._pending
            if pending is None or msg.image_num != pending.image_num:
                log.debug("chunk %s/%s without announce: ignored", msg.image_num, msg.index)
                return
            if msg.index >= pending.chunks:
                log.warning("chunk %s/%s beyond the %s announced: ignored",
                            msg.image_num, msg.index, pending.chunks)
                return
            pending.parts.setdefault(msg.index, msg.data)
            if len(pending.parts) < pending.chunks:
                return
            self._pending = None
        # Complete: outside the lock (encryption and disk write).
        self._complete(pending, at)

    # --- timers (main thread) ---------------------------------------------
    def check_timeouts(self, now: int) -> None:
        """Abandon the image in progress if its announce is too old."""
        with self._lock:
            self._check_timeout(now)

    def _check_timeout(self, now: int) -> None:
        pending = self._pending
        if pending is not None and now - pending.announced_at >= config.IMAGE_ABANDON_S * 1000:
            self._abandon(f"{config.IMAGE_ABANDON_S} s elapsed")

    def _abandon(self, reason: str) -> None:
        pending = self._pending
        self._pending = None
        log.info("image %s abandoned (%s): %s/%s chunks received",
                 pending.image_num, reason, len(pending.parts), pending.chunks)

    # --- complete image ---------------------------------------------------
    def _complete(self, pending: _Pending, at: int) -> None:
        data = b"".join(pending.parts[i] for i in range(pending.chunks))
        jpeg = extract_jpeg(data)
        if jpeg is None:
            log.warning("image %s rejected: no FF D8 at the start or no FF D9",
                        pending.image_num)
            return
        with self._lock:
            self._live = LiveImage(pending.image_num, at, jpeg)
        if self.state.snapshot().alarm in KEPT_ALARMS:
            self._keep(pending, jpeg, at)

    def _keep(self, pending: _Pending, jpeg: bytes, at: int) -> None:
        # image_num restarts at 1 after a board restart: the name also
        # carries the reception time.
        name = f"{at}_{pending.image_num}.enc"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        path = self.images_dir / name
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(self._fernet.encrypt(jpeg))
        temporary.replace(path)
        self.storage.add_image(pending.image_num, pending.sent_size, len(jpeg), name, at,
                               at + config.IMAGE_RETENTION_DAYS * DAY_MS)
        log.info("image %s kept (encrypted, %s bytes)", pending.image_num, len(jpeg))

    # --- dashboard (any thread) -------------------------------------------
    def live_image(self) -> LiveImage | None:
        with self._lock:
            return self._live

    def read_kept_image(self, file_path: str) -> bytes | None:
        """Decrypt a kept image in memory (never written in clear)."""
        path = self.images_dir / Path(file_path).name   # no path from outside images_dir
        try:
            return self._fernet.decrypt(path.read_bytes())
        except FileNotFoundError:
            log.warning("kept image missing on disk: %s", path.name)
        except InvalidToken:
            log.warning("kept image unreadable (wrong IMAGE_KEY?): %s", path.name)
        return None

    # --- retention --------------------------------------------------------
    def purge(self, now: int) -> int:
        """Delete expired images: the encrypted file first, then the row."""
        count = 0
        for row in self.storage.expired_images(now):
            (self.images_dir / Path(row["file_path"]).name).unlink(missing_ok=True)
            self.storage.delete_image(row["id"])
            count += 1
        if count:
            log.info("%s expired images deleted", count)
        return count
