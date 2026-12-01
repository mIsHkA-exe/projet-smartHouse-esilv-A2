"""Tests of smarthouse.images (acceptance criteria section 12, images).

Run from Server/:  python -m unittest discover -s tests -v
"""

import math
import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from smarthouse import config
from smarthouse import contract as c
from smarthouse.config import ConfigError
from smarthouse.images import ImageService, extract_jpeg
from smarthouse.mqtt_link import Router
from smarthouse.state import SharedState
from smarthouse.storage import DAY_MS, Storage

T0 = 1_795_000_000_000
KEY = Fernet.generate_key().decode()   # generated for the test, never a real key

# Fake JPEG: start marker, body, end marker, then padding of the board.
JPEG = b"\xff\xd8" + bytes(range(256)) * 12 + b"PRIVATE" + b"\xff\xd9"
SENT = JPEG + b"\x00" * 40


def state_msg(alarm: c.Alarm) -> c.StateMsg:
    light = c.StatusLight.GREEN if alarm is c.Alarm.LATENT else c.StatusLight.RED
    return c.StateMsg(alarm, False, light, True)


class ImagesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        data_dir = Path(self.tmp.name)
        self.images_dir = data_dir / "images"
        self.db = Storage(data_dir / "smarthouse.db")
        self.state = SharedState()
        self.router = Router(self.db, self.state)
        self.images = ImageService(self.db, self.state, self.images_dir, KEY)
        self.images.register(self.router)
        self.set_alarm(c.Alarm.LATENT)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def set_alarm(self, alarm: c.Alarm) -> None:
        self.state.set_board_state(state_msg(alarm))

    def send(self, image_num: int, data: bytes, at: int, skip: tuple = (),
             order=None) -> None:
        """Announce one image, then send its chunks through the router."""
        chunks = math.ceil(len(data) / c.CHUNK_SIZE)
        self.router.handle(c.ImageAnnounceMsg(image_num, len(data), chunks), at)
        for index in order if order is not None else range(chunks):
            if index in skip:
                continue
            part = data[index * c.CHUNK_SIZE:(index + 1) * c.CHUNK_SIZE]
            self.router.handle(c.ImageChunkMsg(image_num, index, part), at + 100 + index)

    def kept_files(self) -> list[Path]:
        return sorted(self.images_dir.glob("*")) if self.images_dir.exists() else []


class ExtractJpegTest(unittest.TestCase):
    def test_cut_after_first_end_marker(self):
        self.assertEqual(extract_jpeg(SENT), JPEG)
        self.assertEqual(extract_jpeg(b"\xff\xd8ab\xff\xd9cd\xff\xd9"), b"\xff\xd8ab\xff\xd9")

    def test_rejected(self):
        self.assertIsNone(extract_jpeg(b"\x00" + SENT))         # no FF D8 at the start
        self.assertIsNone(extract_jpeg(b"\xff\xd8abcdef"))      # no FF D9
        self.assertIsNone(extract_jpeg(b"\xff\xd9"))
        self.assertIsNone(extract_jpeg(b""))


class ReassemblyTest(ImagesTestCase):
    def test_complete_image_shown_live(self):
        self.send(1, SENT, T0)
        live = self.images.live_image()
        self.assertEqual((live.image_num, live.jpeg), (1, JPEG))

    def test_chunks_out_of_order(self):
        chunks = math.ceil(len(SENT) / c.CHUNK_SIZE)
        self.send(2, SENT, T0, order=reversed(range(chunks)))
        self.assertEqual(self.images.live_image().jpeg, JPEG)

    def test_missing_chunk_abandoned_at_next_announce(self):
        with self.assertLogs("smarthouse.images", "INFO") as logs:
            self.send(1, SENT, T0, skip=(1,))
            self.send(2, SENT, T0 + 3000)
        self.assertIn("abandoned (next announce)", logs.output[0])
        self.assertEqual(self.images.live_image().image_num, 2)

    def test_missing_chunk_abandoned_after_10_s(self):
        self.send(1, SENT, T0, skip=(2,))
        with self.assertLogs("smarthouse.images", "INFO"):
            self.images.check_timeouts(T0 + config.IMAGE_ABANDON_S * 1000)
        # The late chunk can no longer complete the image.
        self.router.handle(c.ImageChunkMsg(1, 2, SENT[2048:3072]), T0 + 10_500)
        self.assertIsNone(self.images.live_image())

    def test_late_chunk_after_10_s_without_timer(self):
        self.send(1, SENT, T0, skip=(2,))
        with self.assertLogs("smarthouse.images", "INFO"):
            self.router.handle(c.ImageChunkMsg(1, 2, SENT[2048:3072]), T0 + 11_000)
        self.assertIsNone(self.images.live_image())

    def test_not_abandoned_before_10_s(self):
        self.send(1, SENT, T0, skip=(2,))
        self.images.check_timeouts(T0 + 9_999)
        self.router.handle(c.ImageChunkMsg(1, 2, SENT[2048:3072]), T0 + 9_999)
        self.assertEqual(self.images.live_image().jpeg, JPEG)

    def test_chunk_of_another_image_ignored(self):
        self.send(1, SENT, T0, skip=(0,))
        self.router.handle(c.ImageChunkMsg(7, 0, SENT[:1024]), T0 + 500)
        self.assertIsNone(self.images.live_image())

    def test_invalid_jpeg_rejected(self):
        for data in (b"\x00\x00" + SENT, b"\xff\xd8" + b"x" * 3000):
            with self.subTest(start=data[:2]), self.assertLogs("smarthouse.images", "WARNING"):
                self.send(1, data, T0)
            self.assertIsNone(self.images.live_image())
        self.set_alarm(c.Alarm.INTRUSION)
        with self.assertLogs("smarthouse.images", "WARNING"):
            self.send(2, b"\xff\xd8" + b"x" * 3000, T0)
        self.assertEqual(self.kept_files(), [])

    def test_no_validation_by_size(self):
        # Announced size includes padding: never compared with the JPEG size.
        self.send(1, SENT, T0)
        self.assertEqual(len(self.images.live_image().jpeg), len(JPEG))


class KeepTest(ImagesTestCase):
    def test_latent_image_never_written(self):
        self.send(1, SENT, T0)
        self.assertIsNotNone(self.images.live_image())
        self.assertEqual(self.kept_files(), [])
        self.assertEqual(self.db.list_images(), [])

    def test_intrusion_image_encrypted(self):
        for alarm in (c.Alarm.INTRUSION, c.Alarm.ALERT):
            with self.subTest(alarm=alarm):
                self.set_alarm(alarm)
                at = T0 + (1000 if alarm is c.Alarm.ALERT else 0)
                with self.assertLogs("smarthouse.images", "INFO"):
                    self.send(3, SENT, at)
        rows = self.db.list_images()
        self.assertEqual(len(rows), 2)
        row = rows[-1]
        self.assertEqual(row["file_path"], f"{T0 + 100 + 3}_3.enc")
        self.assertEqual((row["sent_size"], row["jpeg_size"]), (len(SENT), len(JPEG)))
        self.assertEqual(row["expires_at"], row["received_at"] + 7 * DAY_MS)
        # Encrypted on disk: no JPEG in clear, decrypted only in memory.
        raw = (self.images_dir / row["file_path"]).read_bytes()
        self.assertNotIn(b"PRIVATE", raw)
        self.assertFalse(raw.startswith(b"\xff\xd8"))
        self.assertEqual(self.images.read_kept_image(row["file_path"]), JPEG)
        self.assertEqual([p.suffix for p in self.kept_files()], [".enc", ".enc"])

    def test_same_number_after_board_restart(self):
        self.set_alarm(c.Alarm.INTRUSION)
        with self.assertLogs("smarthouse.images", "INFO"):
            self.send(1, SENT, T0)
            self.send(1, SENT, T0 + 60_000)   # image_num restarts at 1
        self.assertEqual(len(self.kept_files()), 2)

    def test_wrong_key_cannot_read(self):
        self.set_alarm(c.Alarm.INTRUSION)
        with self.assertLogs("smarthouse.images", "INFO"):
            self.send(1, SENT, T0)
        name = self.db.list_images()[0]["file_path"]
        other = ImageService(self.db, self.state, self.images_dir, Fernet.generate_key().decode())
        with self.assertLogs("smarthouse.images", "WARNING"):
            self.assertIsNone(other.read_kept_image(name))

    def test_path_outside_images_dir_refused(self):
        outside = Path(self.tmp.name) / "smarthouse.db"
        with self.assertLogs("smarthouse.images", "WARNING"):
            self.assertIsNone(self.images.read_kept_image("../smarthouse.db"))
        self.assertTrue(outside.exists())

    def test_purge_after_7_days(self):
        self.set_alarm(c.Alarm.INTRUSION)
        with self.assertLogs("smarthouse.images", "INFO"):
            self.send(1, SENT, T0)
            self.send(2, SENT, T0 + 2 * DAY_MS)
        self.assertEqual(self.images.purge(T0 + 7 * DAY_MS - 1000), 0)
        with self.assertLogs("smarthouse.images", "INFO"):
            self.assertEqual(self.images.purge(T0 + 7 * DAY_MS + 1000), 1)
        self.assertEqual(len(self.kept_files()), 1)
        self.assertEqual([r["image_num"] for r in self.db.list_images()], [2])

    def test_purge_when_file_already_gone(self):
        self.set_alarm(c.Alarm.INTRUSION)
        with self.assertLogs("smarthouse.images", "INFO"):
            self.send(1, SENT, T0)
        for path in self.kept_files():
            path.unlink()
        with self.assertLogs("smarthouse.images", "INFO"):
            self.assertEqual(self.images.purge(T0 + 8 * DAY_MS), 1)
        self.assertEqual(self.db.list_images(), [])

    def test_invalid_key_refused(self):
        with self.assertRaises(ConfigError) as ctx:
            ImageService(self.db, self.state, self.images_dir, "key-example")
        self.assertNotIn("key-example", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
