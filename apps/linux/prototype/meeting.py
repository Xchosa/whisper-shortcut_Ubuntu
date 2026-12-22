"""Local-only minute processing of the recorder's growing or finalized WAV."""
import hashlib
import io
import math
import threading
import time
import wave

from history_store import HistoryError, MAX_TEXT_BYTES
from transcription_client import TranscriptionError, check_cancelled, send_audio

RATE = 16000
MINUTE = RATE * 60
# GStreamer wavenc 1.24 writes this placeholder until EOS patches the header.
OPEN_FRAMES = 0x7FFF0000 // 2


def dictionary(root):
    try:
        with (root / "dictionary.txt").open("rb") as source:
            data = source.read(181)
        if len(data) > 180:
            raise TranscriptionError("terms")
        return " ".join(data.decode("utf-8").split())
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        raise TranscriptionError("terms") from None


def wav_bytes(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(pcm)
    return buffer.getvalue()


def read_minute(path, index, final):
    """Reopen after EOS to respect the patched length and exclude trailing tags."""
    try:
        if not final and path.stat().st_size < 44 + (index + 1) * MINUTE * 2:
            return None, None
        with wave.open(str(path), "rb") as source:
            if source.getparams()[:3] != (1, 2, RATE):
                raise TranscriptionError("invalid_audio")
            frames = source.getnframes()
            if frames == OPEN_FRAMES:
                # Interrupted app recordings retain the placeholder. Only accept
                # the recorder's fixed PCM layout when inferring the real length.
                with path.open("rb") as f:
                    header = f.read(44)
                if header[36:40] != b"data":
                    raise TranscriptionError("invalid_audio")
                frames = (path.stat().st_size - 44) // 2
            start = index * MINUTE
            available = frames - start
            if not final and available < MINUTE:
                return None, None
            if frames <= 0 or available < 0:
                raise TranscriptionError("invalid_audio")
            source.setpos(start)
            pcm = source.readframes(min(MINUTE, available))
            if len(pcm) != min(MINUTE, available) * 2:
                raise TranscriptionError("invalid_audio")
            return pcm, math.ceil(frames / MINUTE)
    except (OSError, EOFError, wave.Error, ValueError):
        raise TranscriptionError("invalid_audio") from None


class Meeting:
    def __init__(self, history, entry_id, live=False):
        self.history = history
        self.entry_id = entry_id
        self.final = threading.Event()
        if not live:
            self.final.set()
        self.progress = (0, None, None)

    def __call__(self, path, config, cancelled, attach):
        if config.provider != "local":
            raise TranscriptionError("local_service")
        terms = dictionary(self.history.root)
        parts = []
        seconds = requests = size = 0
        try:
            while True:
                check_cancelled(cancelled)
                index = len(parts)
                final = self.final.is_set()
                pcm, count = read_minute(path, index, final)
                if pcm is None:
                    self.final.wait(0.5)
                    continue
                if not pcm:
                    break
                finish = time.monotonic() + (count - index) * seconds / requests if requests else None
                self.progress = (index, count, finish)
                digest = hashlib.sha256(f"de1:{config.model}:{terms}\0".encode())
                digest.update(pcm)
                key = digest.hexdigest()
                text = self.history.cached_part(self.entry_id, index, key)
                if text is None:
                    start = time.monotonic()
                    text = send_audio(wav_bytes(pcm), config, cancelled, attach,
                                      terms=terms, minute=index)
                    check_cancelled(cancelled)
                    seconds += time.monotonic() - start
                    requests += 1
                    if len(text.encode()) + size > MAX_TEXT_BYTES:
                        raise TranscriptionError("response")
                    self.history.save_part(self.entry_id, index, key, text)
                size += len(text.encode()) + 1
                parts.append(text)
                self.progress = (len(parts), count, None)
                if final and len(parts) == count:
                    break
            result = "\n".join(filter(None, parts))
            if not result or len(result.encode()) > MAX_TEXT_BYTES:
                raise TranscriptionError("response")
            return result
        except HistoryError:
            raise TranscriptionError("storage") from None
