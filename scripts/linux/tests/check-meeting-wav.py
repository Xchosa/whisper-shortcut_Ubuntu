"""Verify real wavenc headers during/after capture using synthetic audio only."""
from pathlib import Path
import sys
import tempfile
import threading

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/linux/prototype"))
from meeting import MINUTE, RATE, read_minute

Gst.init(None)
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "sample.wav"
    pipeline = Gst.parse_launch(
        "audiotestsrc num-buffers=62 samplesperbuffer=16000 ! "
        "audio/x-raw,format=S16LE,rate=16000,channels=1 ! identity name=gate ! "
        "wavenc ! filesink buffer-mode=unbuffered name=output")
    pipeline.get_by_name("output").set_property("location", str(path))
    ready = threading.Event()
    resume = threading.Event()

    def gate(element, buffer):
        if buffer.pts == 61 * Gst.SECOND:
            ready.set()
            resume.wait(10)

    pipeline.get_by_name("gate").connect("handoff", gate)
    try:
        pipeline.set_state(Gst.State.PLAYING)
        assert ready.wait(10)
        assert len(read_minute(path, 0, False)[0]) == MINUTE*2
        assert read_minute(path, 1, False)[0] is None
        assert len(read_minute(path, 1, True)[0]) == RATE*2
        resume.set()
        message = pipeline.get_bus().timed_pop_filtered(
            10 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
        assert message and message.type == Gst.MessageType.EOS
        assert len(read_minute(path, 1, True)[0]) == RATE*4
        print("GStreamer growing WAV, interrupted tail and finalized tail OK")
    finally:
        resume.set()
        pipeline.set_state(Gst.State.NULL)
