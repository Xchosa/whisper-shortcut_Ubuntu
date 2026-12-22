"""GTK + GStreamer meeting lifecycle, synthetic inputs and fake inference only."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/linux/prototype"))
import desktop_demo as d
import meeting


def source():
    element = d.Gst.ElementFactory.make("audiotestsrc", None)
    element.set_property("num-buffers", 62)
    element.set_property("samplesperbuffer", 16000)
    element.set_property("freq", 400)
    return element


with tempfile.TemporaryDirectory() as directory:
    os.environ.update(WHISPER_SHORTCUT_DATA_DIR=directory,
                      WHISPER_SHORTCUT_ENV_FILE=directory+"/absent",
                      TRANSCRIPTION_PROVIDER="local")
    d.APP_ID += ".SyntheticMeeting"
    app = d.Demo()
    app.find_sources = lambda: None
    results = []

    def begin():
        # Use the same pipeline as combined capture with one synthetic source.
        app.set_sources([SimpleNamespace(create_element=lambda _: source(),
                                         get_display_name=lambda: "Synthetic")])
        capture = app.start_capture
        app.start_capture = lambda _: capture("microphone")
        app.start_meeting()
        return False

    def complete():
        if app.state != "idle":
            return True
        results.append(app.transcript_text == "0\n1" and app.audio_path is None
                       and app.history.get(app.entry_id).status == "completed")
        app.quit()
        return False

    def fake_send(*args, minute, **kwargs):
        return str(minute)

    with patch.object(meeting, "send_audio", fake_send):
        d.GLib.timeout_add(200, begin)
        d.GLib.timeout_add(500, complete)
        d.GLib.timeout_add_seconds(20, app.quit)
        app.run([sys.argv[0]])
    assert results == [True]
    print("GTK synthetic meeting capture, EOS, minute assembly and save OK")
