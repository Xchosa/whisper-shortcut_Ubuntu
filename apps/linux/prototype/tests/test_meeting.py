import io
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from history_store import HistoryStore
from meeting import Meeting, MINUTE, OPEN_FRAMES, wav_bytes
from transcription_config import LocalTranscriptionConfig, TranscriptionConfig
from transcription_client import TranscriptionError


class MeetingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.history = HistoryStore(self.root)
        self.id = self.history.create_recording().id
        self.path = self.history.audio_path(self.id)
        self.cancel = threading.Event()
        self.config = LocalTranscriptionConfig()

    def process(self, job=None):
        return (job or Meeting(self.history, self.id))(
            self.path, self.config, self.cancel, lambda c: None)

    def growing(self):
        data = bytearray(wav_bytes(bytes(2*MINUTE + 200)))
        data[4:8] = (2*OPEN_FRAMES+36).to_bytes(4, "little")
        data[40:44] = (2*OPEN_FRAMES).to_bytes(4, "little")
        self.path.write_bytes(data)

    def test_live_waits_for_eos_before_tail(self):
        self.growing()
        job = Meeting(self.history, self.id, live=True)
        lengths = []

        def send(audio, *args, **kwargs):
            with wave.open(io.BytesIO(audio)) as f:
                lengths.append(f.getnframes())
            if len(lengths) == 1:
                self.path.write_bytes(wav_bytes(bytes(2*MINUTE+200)))
                job.final.set()
            return str(len(lengths))

        with patch("meeting.send_audio", send):
            self.assertEqual(self.process(job), "1\n2")
        self.assertEqual(lengths, [MINUTE, 100])

    def test_crash_reuses_first_minute_and_invalidates_changed_dictionary(self):
        self.growing()
        with patch("meeting.send_audio", side_effect=["eins", TranscriptionError("timeout")]):
            with self.assertRaises(TranscriptionError):
                self.process()
        self.history = HistoryStore(self.root)
        self.history.mark_transcribing(self.id)
        with patch("meeting.send_audio", return_value="zwei") as send:
            self.assertEqual(self.process(), "eins\nzwei")
            self.assertEqual(send.call_count, 1)
            (self.root/"dictionary.txt").write_text("Köln\nTest")
            self.assertEqual(self.process(), "zwei\nzwei")
            self.assertEqual(send.call_count, 3)
            self.assertEqual(send.call_args.kwargs["terms"], "Köln Test")
        self.history.mark_cancelled(self.id)
        self.history.delete(self.id)
        with self.history._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM meeting_parts").fetchone()[0], 0)

    def test_two_hours_and_silent_minutes(self):
        length = 120*MINUTE*2
        header = bytearray(wav_bytes(b""))
        header[4:8] = (length+36).to_bytes(4, "little")
        header[40:44] = length.to_bytes(4, "little")
        with self.path.open("wb") as f:
            f.write(header)
            f.truncate(44+length)
        seen = []

        def send(*args, minute, **kwargs):
            seen.append(minute)
            return str(minute) if minute in (0, 119) else ""

        with patch("meeting.send_audio", send):
            self.assertEqual(self.process(), "0\n119")
        self.assertEqual(seen, list(range(120)))

    def test_unclear_keeps_audio_after_restart(self):
        self.path.write_bytes(wav_bytes(bytes(100)))
        self.history.save_transcript(self.id, "[00:00 unverständlich]", "local", "small")
        HistoryStore(self.root)
        self.assertTrue(self.path.exists())

    def test_cloud_and_cancel_never_send(self):
        with patch("meeting.send_audio") as send:
            self.cancel.set()
            with self.assertRaises(TranscriptionError):
                self.process()
            self.cancel.clear()
            self.config = TranscriptionConfig("dummy", "test/model")
            with self.assertRaises(TranscriptionError):
                self.process()
            send.assert_not_called()
