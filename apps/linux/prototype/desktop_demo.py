"""Disposable desktop demo: all capture, playback and keyring tests are opt-in."""
import ast
import locale
import os
from pathlib import Path
import sys
import threading
import time
import uuid

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Gst", "1.0")
gi.require_version("Secret", "1")
# Load Gsk explicitly so PyGObject can marshal snapshot node subclasses.
from gi.repository import Gdk, Gio, GLib, Gsk, Gst, Gtk, Secret
from transcription_config import ConfigError, load_config
from transcription_client import TranscriptionError
from transcription_job import TranscriptionJob
from meeting import Meeting
from history_store import HistoryStore, HistoryError, export_text
from history_panel import HistoryPanel

Gst.init(None)
APP_ID = "io.github.Xchosa.WhisperShortcut.Prototype"


def translate(message):
    """Prototype-only singular PO reader; production uses compiled gettext."""
    return TRANSLATIONS.get(message, message)


def translations():
    if not os.environ.get("LANGUAGE", locale.getlocale()[0] or "").startswith("de"):
        return {}
    catalog = {}
    key = None
    for line in (Path(__file__).parent / "po/de.po").read_text().splitlines():
        if line.startswith("msgid "):
            key = ast.literal_eval(line[6:])
        elif line.startswith("msgstr ") and key:
            catalog[key] = ast.literal_eval(line[7:])
    return catalog


TRANSLATIONS = translations()
_ = translate


class Demo(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("toggle-recording", 0, GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Activate the recording action", None)
        self.add_main_option("smoke-test", 0, GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Check window rendering without capture", None)
        self.window = None
        self.pipeline = None
        self.bus = None
        self.bus_handler = None
        self.state = "idle"
        self.stop_timeout = None
        self.audio_path = None
        self.started_at = None
        self.devices = []
        self.background_held = False
        self.history = None
        self.entry_id = None
        self.unsaved = None
        self.history_offset = 0
        self.smoke = False
        self.exit_code = 0
        self.keyring_cancel = None
        self.pending_quit = False
        self.pending_toggle = False
        self.transcription_task = None
        self.live_error = None
        self.transcript_text = ""
        self.visible_provider = "local"

    def do_command_line(self, command_line):
        options = command_line.get_options_dict()
        smoke = options.contains("smoke-test")
        if smoke and self.window is not None:
            command_line.set_exit_status(2)
            return 2
        self.smoke = smoke
        self.activate()
        if options.contains("toggle-recording"):
            if self.state == "recording":
                self.stop()
            elif self.state == "idle":
                if self.devices:
                    self.start_capture("microphone")
                else:
                    self.pending_toggle = not self.pending_toggle
        return 0

    def do_activate(self):
        if self.window:
            self.window.present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title=_("WhisperShortcut — Transcription prototype"))
        self.window.set_default_size(700, 820)
        self.window.connect("close-request", self.close_window)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=20, margin_bottom=20, margin_start=20, margin_end=20)
        page = Gtk.ScrolledWindow()
        page.set_child(box)
        self.window.set_child(page)
        warning = Gtk.Label(label=_("German meeting mode transcribes locally while recording. Other recordings wait for Transcribe. OpenRouter requires explicit cloud configuration."),
                            wrap=True, xalign=0)
        box.append(warning)
        self.status = Gtk.Label(label=_("Idle"), wrap=True, xalign=0)
        box.append(self.status)
        box.append(Gtk.Label(label=_("Transcript"), xalign=0))
        transcript = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        transcript.set_tooltip_text(_("Transcripts are saved locally. Failed recordings remain available for retry."))
        self.transcript_buffer = transcript.get_buffer()
        transcript_scroll = Gtk.ScrolledWindow(min_content_height=140)
        transcript_scroll.set_child(transcript)
        box.append(transcript_scroll)
        self.history_panel = HistoryPanel(_, self.open_history, self.confirm_delete_history, self.page_history)
        box.append(self.history_panel.widget)
        self.microphone = Gtk.DropDown.new_from_strings([_("Finding audio sources…")])
        self.microphone.set_tooltip_text(_("Microphone source"))
        box.append(self.microphone)
        # A monitor source is intentionally explicit; no silent mic-only fallback.
        self.monitor = Gtk.Entry(placeholder_text=_("System monitor source (default: @DEFAULT_MONITOR@)"))
        self.monitor.set_text("@DEFAULT_MONITOR@")
        box.append(self.monitor)
        for label, callback in [
            ("Start German meeting (microphone + system, live local transcription)",
             lambda *_: self.start_meeting()),
            ("Record microphone", lambda *_: self.start_capture("microphone")),
            ("Record system audio", lambda *_: self.start_capture("system")),
            ("Record microphone + system audio", lambda *_: self.start_capture("combined")),
            ("Stop and finalize", lambda *_: self.stop()),
            ("Cancel operation", lambda *_: self.cancel()),
            ("Play last recording", lambda *_: self.play()),
            ("Delete recording", lambda *_: self.delete_recording()),
            ("Transcribe recording", lambda *_: self.transcribe_recording()),
            ("Retry saving transcript", lambda *_: self.retry_save()),
            ("Export transcript", lambda *_: self.export_transcript()),
            ("Copy transcript", lambda *_: self.copy_transcript()),
            ("Copy harmless test text", lambda *_: self.window.get_clipboard().set("WhisperShortcut clipboard test")),
            ("Shortcut setup", lambda *_: self.shortcut_help()),
            ("Test disposable keyring value", lambda *_: self.keyring_test()),
            ("Cancel keyring test", lambda *_: self.cancel_keyring()),
            ("Quit", lambda *_: self.request_quit()),
        ]:
            button = Gtk.Button(label=_(label))
            if label == "Transcribe recording":
                self.transcribe_button = button
            button.connect("clicked", callback)
            box.append(button)
        self.background = Gtk.CheckButton(label=_("Keep running when the window closes"))
        self.background.connect("toggled", self.background_changed)
        box.append(self.background)
        try:
            self.show_provider(load_config())
        except ConfigError as error:
            self.say(str(error))
        try:
            self.history = HistoryStore()
            self.refresh_history()
            entries = self.history.list_entries(limit=1)
            if entries:
                self.open_history(entries[0].id)
        except HistoryError as error:
            self.say(str(error))
        self.window.present()
        GLib.timeout_add(250, self.tick)
        if self.smoke:
            GLib.timeout_add(1200, self.smoke_check)
        else:
            threading.Thread(target=self.find_sources, daemon=True).start()

    def say(self, message):
        self.status.set_text(_(message))

    def find_sources(self):
        monitor = Gst.DeviceMonitor.new()
        try:
            monitor.set_property("show-all", True)
            monitor.add_filter("Audio/Source", None)
            monitor.start()
            devices = monitor.get_devices()
            GLib.idle_add(self.set_sources, devices)
        except Exception:
            GLib.idle_add(self.say, "Audio source discovery failed.")
        finally:
            monitor.stop()

    def set_sources(self, devices):
        authorized = self.pending_toggle and self.state == "idle"
        self.pending_toggle = False
        self.devices = devices
        names = [device.get_display_name() for device in devices]
        self.microphone.set_model(Gtk.StringList.new(names or [_("No microphone sources found")]))
        if not devices:
            self.say("No microphone sources found")
        elif authorized:
            self.start_capture("microphone")

    def background_changed(self, button):
        if button.get_active() and not self.background_held:
            self.hold()
            self.background_held = True
        elif not button.get_active() and self.background_held:
            self.release()
            self.background_held = False

    def close_window(self, *_):
        self.pending_toggle = False
        if not self.can_leave_text():
            return True
        if self.state == "exporting":
            self.say("Another operation is active.")
            return True
        if self.state == "transcribing":
            self.say("Cancel transcription before closing.")
            return True
        if self.state in {"recording", "stopping"}:
            self.say("Stop or cancel recording before closing.")
            return True
        if self.background.get_active():
            self.window.set_visible(False)
        else:
            self.request_quit()
        return True

    def start_meeting(self):
        try:
            config = load_config()
        except ConfigError as error:
            self.say(str(error))
            return
        if config.provider != "local":
            self.say("Switch to local transcription to start a German meeting.")
            return
        if self.start_capture("combined"):
            self.start_job(config, live=True)

    def start_capture(self, mode):
        self.pending_toggle = False
        if self.state not in {"idle", "playing"}:
            self.say("Another recording is active.")
            return
        if self.state == "playing":
            self.cancel(delete_audio=False)
        if not self.can_leave_text():
            return
        if not self.history:
            self.say(str(HistoryError()))
            return
        index = self.microphone.get_selected()
        if mode != "system" and index >= len(self.devices):
            self.say("No microphone sources found")
            return
        try:
            entry = self.history.create_recording()
        except HistoryError as error:
            self.say(str(error))
            return
        self.entry_id = entry.id
        self.live_error = None
        self.audio_path = self.history.audio_path(entry.id)
        self.transcript_text = ""
        self.transcript_buffer.set_text("")
        self.refresh_history()
        try:
            pipeline = Gst.parse_launch(
                "audiomixer name=mix ! audioconvert ! audioresample ! "
                "audio/x-raw,format=S16LE,rate=16000,channels=1 ! wavenc ! "
                "filesink buffer-mode=unbuffered name=output")
            self.pipeline = pipeline
            pipeline.get_by_name("output").set_property("location", str(self.audio_path))
            sources = []
            if mode != "system":
                sources.append(self.devices[index].create_element(None))
            if mode != "microphone":
                source = Gst.ElementFactory.make("pulsesrc", None)
                if source is None:
                    raise RuntimeError("PulseAudio source plugin unavailable")
                source.set_property("device", self.monitor.get_text().strip() or "@DEFAULT_MONITOR@")
                sources.append(source)
            for source in sources:
                if source is None:
                    raise RuntimeError("Audio source unavailable")
                chain = [source, Gst.ElementFactory.make("queue"),
                         Gst.ElementFactory.make("audioconvert"),
                         Gst.ElementFactory.make("audioresample")]
                for element in chain:
                    if element is None:
                        raise RuntimeError("Audio plugin unavailable")
                    pipeline.add(element)
                for before, after in zip(chain, chain[1:]):
                    if not before.link(after):
                        raise RuntimeError("Audio link failed")
                if not chain[-1].link(pipeline.get_by_name("mix")):
                    raise RuntimeError("Audio mixer link failed")
            self.watch_pipeline()
            self.state = "recording"
            self.started_at = time.monotonic()
            if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Audio start failed")
            self.say("Recording — use Stop to finalize or Cancel to delete.")
            return True
        except Exception:
            self.release_pipeline()
            self.state = "idle"
            self.persist_status("mark_failed", "capture")
            self.say("Audio capture failed. Check source, permissions and device availability.")

    def watch_pipeline(self):
        self.bus = self.pipeline.get_bus()
        self.bus.add_signal_watch()
        self.bus_handler = self.bus.connect("message", self.message)

    def message(self, bus, message):
        if message.type == Gst.MessageType.ERROR:
            # Playback uses an already-valid recording; an output failure must
            # preserve it for retry. Failed captures are retained but may be incomplete.
            self.release_pipeline()
            was_capture = self.state in {"recording", "stopping"}
            if was_capture:
                self.abort_live()
            self.state = "idle"
            if was_capture:
                self.persist_status("mark_failed", "capture")
            self.say("Audio operation failed. Check device availability.")
        elif message.type == Gst.MessageType.EOS:
            was_capture = self.state in {"recording", "stopping"}
            self.release_pipeline()
            self.state = "idle"
            if was_capture and not self.persist_status("mark_ready"):
                self.abort_live()
                return
            if was_capture and self.transcription_task:
                if not self.persist_status("mark_transcribing"):
                    self.abort_live()
                    return
                self.state = "transcribing"
                self.transcription_task.transcriber.final.set()
                self.say("Transcribing locally…")
                return
            if was_capture and self.live_error:
                self.say(TranscriptionError(self.live_error).message)
                return
            self.say("Recording saved locally. Listen back to verify both content and sources."
                     if was_capture else "Playback finished.")
            if self.pending_quit:
                self.quit()

    def tick(self):
        if self.state == "recording":
            message = _("Recording — seconds elapsed: {seconds}").format(
                seconds=int(time.monotonic() - self.started_at))
            if self.transcription_task:
                message += _(" · Minutes transcribed: {n}").format(
                    n=self.transcription_task.transcriber.progress[0])
            elif self.live_error:
                message += _(" · Transcription paused. Retry after stopping.")
            self.status.set_text(message)
        elif self.state == "transcribing" and self.transcription_task.config.provider == "local":
            done, total, eta = self.transcription_task.transcriber.progress
            if total:
                message = _("Transcribing part {n} of {total}").format(n=min(done+1, total), total=total)
                if eta is not None and eta > time.monotonic():
                    seconds = max(1, round(eta - time.monotonic()))
                    message += _(" · About {seconds} s left").format(seconds=seconds)
                self.status.set_text(message)
        return True

    def stop(self):
        self.pending_toggle = False
        if self.state == "transcribing":
            self.cancel_transcription()
            return
        if self.state == "recording":
            self.state = "stopping"
            self.say("Finalizing recording…")
            self.stop_timeout = GLib.timeout_add_seconds(10, self.stop_failed)
            self.pipeline.send_event(Gst.Event.new_eos())
        elif self.state == "playing":
            self.cancel(delete_audio=False)

    def stop_failed(self):
        self.abort_live()
        self.stop_timeout = None
        self.release_pipeline()
        self.state = "idle"
        self.persist_status("mark_failed", "capture")
        self.pending_quit = False
        self.say("Audio finalization timed out; recording retained for inspection.")
        return False

    def release_pipeline(self):
        if self.stop_timeout:
            GLib.source_remove(self.stop_timeout)
            self.stop_timeout = None
        if self.pipeline:
            self.pipeline.set_state(Gst.State.NULL)
        if self.bus:
            if self.bus_handler:
                self.bus.disconnect(self.bus_handler)
            self.bus.remove_signal_watch()
        self.pipeline = self.bus = self.bus_handler = None

    def delete_audio(self):
        if self.entry_id:
            try:
                self.history.discard_recording(self.entry_id)
            except HistoryError as error:
                # Capture has stopped even if deletion failed; keep it retryable.
                try:
                    self.history.mark_failed(self.entry_id, "storage")
                except HistoryError:
                    pass
                self.say(str(error))
                return False
            self.entry_id = None
            self.audio_path = None
            self.transcript_text = ""
            self.transcript_buffer.set_text("")
            self.refresh_history()
        return True

    def abort_live(self):
        if self.transcription_task:
            self.transcription_task.cancel()
            self.transcription_task = None

    def cancel(self, delete_audio=None):
        self.pending_toggle = False
        if self.state == "exporting":
            self.say("Another operation is active.")
            return
        if self.state == "transcribing":
            self.cancel_transcription()
            return
        if delete_audio is None:
            delete_audio = self.state in {"recording", "stopping"}
        self.abort_live()
        self.release_pipeline()
        self.state = "idle"
        if delete_audio and not self.delete_audio():
            return
        self.say("Idle")

    def delete_recording(self):
        if self.state != "idle":
            self.say("Stop or cancel the active operation before deleting the recording.")
            return
        if self.entry_id:
            self.confirm_delete_history(self.entry_id)

    def show_provider(self, config):
        self.visible_provider = config.provider
        label = ("Transcribe recording (local CPU)" if config.provider == "local"
                 else "Transcribe recording (OpenRouter cloud)")
        self.transcribe_button.set_label(_(label))

    def transcribe_recording(self):
        if self.state != "idle":
            self.say("Another operation is active.")
            return
        if not self.can_leave_text():
            return
        if not self.audio_path or not self.audio_path.exists():
            self.say("No completed recording is available.")
            return
        try:
            config = load_config()
        except ConfigError as error:
            self.say(str(error))
            return
        if config.provider != self.visible_provider:
            self.show_provider(config)
            self.say("Provider changed. Review the displayed provider, then press Transcribe again.")
            return
        if not self.persist_status("mark_transcribing"):
            return
        self.start_job(config)

    def start_job(self, config, live=False):
        options = {}
        if config.provider == "local":
            options = dict(transcriber=Meeting(self.history, self.entry_id, live), timeout=12*3600)
        job = TranscriptionJob(self.audio_path, config, GLib.idle_add,
                               self.finish_transcription, **options)
        self.transcription_task = job
        if not live:
            self.state = "transcribing"
            self.say("Transcribing locally…" if config.provider == "local" else "Transcribing with OpenRouter…")
        try:
            job.start()
        except Exception:
            if live:
                self.abort_live()
                self.live_error = "local_unavailable"
                return
            self.cancel_transcription()
            self.say("Transcription could not start. Your recording is kept for retry.")

    def finish_transcription(self, job, text, error):
        if self.transcription_task is job and self.state in {"recording", "stopping"}:
            self.transcription_task = None
            self.live_error = error or "response"
            return
        if self.transcription_task is not job or self.state != "transcribing":
            return
        self.transcription_task = None
        self.state = "idle"
        if error:
            self.persist_status("mark_failed", error)
            self.say(TranscriptionError(error).message)
            return
        if not isinstance(text, str) or not text.strip():
            self.persist_status("mark_failed", "response")
            self.say(TranscriptionError("response").message)
            return
        self.transcript_text = text
        self.transcript_buffer.set_text(text)
        self.unsaved = (self.entry_id, text, job.config.provider, job.config.model)
        self.retry_save()

    def cancel_transcription(self):
        job = self.transcription_task
        self.transcription_task = None  # Invalidate queued callbacks before closing transport.
        if job:
            job.cancel()
        self.state = "idle"
        self.persist_status("mark_cancelled")
        self.say("Transcription cancelled. Your recording is kept for retry.")

    def copy_transcript(self):
        if not self.transcript_text:
            self.say("No transcript is available.")
            return
        self.window.get_clipboard().set(self.transcript_text)
        self.say("Transcript copied.")

    def can_leave_text(self):
        if self.unsaved:
            self.say("Transcript could not be saved. Retry saving or export it before continuing.")
            return False
        return True

    def persist_status(self, method, *args):
        try:
            if not self.history or not self.entry_id:
                raise HistoryError("storage")
            getattr(self.history, method)(self.entry_id, *args)
            self.refresh_history()
            return True
        except HistoryError as error:
            self.say(str(error))
            return False

    def retry_save(self):
        if self.state != "idle" or not self.unsaved:
            return
        try:
            removed = self.history.save_transcript(*self.unsaved)
            self.unsaved = None
            if removed:
                self.audio_path = None
            self.refresh_history()
            self.say("Transcript saved locally. Use Copy or Export to share it." if removed else
                     "Transcript saved. Audio retained for review.")
        except HistoryError as error:
            self.say(str(error))

    def refresh_history(self):
        if not self.history:
            return
        try:
            entries = self.history.list_entries(limit=100, offset=self.history_offset)
            self.history_panel.update(entries, self.history_offset, self.entry_id)
        except HistoryError as error:
            self.say(str(error))

    def page_history(self, direction):
        self.history_offset = max(0, self.history_offset + direction * 100)
        self.refresh_history()

    def open_history(self, entry_id):
        if self.state != "idle" or not self.can_leave_text():
            return
        try:
            entry = self.history.get(entry_id)
            if not entry:
                raise HistoryError("entry")
            self.entry_id = entry.id
            path = self.history.audio_path(entry.id)
            self.audio_path = path if path.exists() else None
            self.transcript_text = entry.text
            self.transcript_buffer.set_text(entry.text)
            self.say("Saved transcript opened." if entry.text else
                     "Recording opened. Use Play or Transcribe to retry.")
        except HistoryError as error:
            self.say(str(error))

    def confirm_delete_history(self, entry_id):
        if self.state != "idle" or not self.can_leave_text():
            return
        dialog = Gtk.AlertDialog(message=_("Delete this history entry and its recording?"),
                                 buttons=[_("Keep"), _("Delete")], default_button=0, cancel_button=0)

        def answered(source, result):
            try:
                choice = source.choose_finish(result)
            except GLib.Error:
                return
            if choice != 1 or self.state != "idle" or not self.can_leave_text():
                return
            try:
                self.history.delete(entry_id)
                if self.entry_id == entry_id:
                    self.entry_id = None
                    self.audio_path = None
                    self.transcript_text = ""
                    self.transcript_buffer.set_text("")
                self.refresh_history()
                self.say("History entry deleted.")
            except HistoryError as error:
                self.say(str(error))
        dialog.choose(self.window, None, answered)

    def export_transcript(self):
        if self.state != "idle" or not self.transcript_text:
            self.say("No idle transcript is available for export.")
            return
        text = self.transcript_text  # Immutable snapshot, independent of dropdown changes.
        pending = self.unsaved
        self.state = "exporting"
        dialog = Gtk.FileDialog(title=_("Export transcript"), initial_name="transcript.txt")

        def selected(source, result):
            try:
                file = source.save_finish(result)
                path = file.get_path()
                if path is None or Path(path).resolve().is_relative_to(self.history.root.resolve()):
                    raise HistoryError("export")
            except GLib.Error:
                self.state = "idle"
                return
            except (HistoryError, OSError, RuntimeError):
                self.state = "idle"
                self.say(str(HistoryError("export")))
                return

            def write():
                error = None
                try:
                    export_text(text, Path(path))
                except HistoryError as failure:
                    error = str(failure)
                GLib.idle_add(finished, error)
            try:
                threading.Thread(target=write, daemon=True).start()
            except RuntimeError:
                self.state = "idle"
                self.say(str(HistoryError("export")))

        def finished(error):
            self.state = "idle"
            if error:
                self.say(error)
            else:
                if self.unsaved is pending:
                    self.unsaved = None  # Export is a durable alternative when DB is unavailable.
                    if pending:
                        self.persist_status("mark_cancelled")
                self.say("Transcript exported.")
            return False
        dialog.save(self.window, None, selected)

    def play(self):
        if self.state != "idle":
            self.say("Stop recording or playback first.")
            return
        if not self.audio_path or not self.audio_path.exists():
            self.say("No test recording available.")
            return
        try:
            self.pipeline = Gst.ElementFactory.make("playbin")
            self.pipeline.set_property("uri", self.audio_path.as_uri())
            self.watch_pipeline()
            self.state = "playing"
            if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Playback failed")
        except Exception:
            self.cancel(delete_audio=False)
            self.say("Audio operation failed. Check device availability.")

    def shortcut_help(self):
        self.say("On GNOME: Settings → Keyboard → Custom Shortcuts. Bind the documented command ending in --toggle-recording. Do not register it until microphone recording works.")

    def keyring_test(self):
        if self.keyring_cancel:
            self.say("Keyring test already running.")
            return
        self.keyring_cancel = Gio.Cancellable()
        schema = Secret.Schema.new(APP_ID, Secret.SchemaFlags.NONE,
                                   {"test": Secret.SchemaAttributeType.STRING})
        attributes = {"test": uuid.uuid4().hex}
        verified = False
        value = uuid.uuid4().hex  # synthetic only; never prints or reads real credentials
        self.say("Testing a disposable keyring value…")

        def clear():
            # Separate cancellable: cleanup must still work after user cancellation.
            Secret.password_clear(schema, attributes, None, cleared)

        def cleared(source, result, *unused):
            try:
                removed = Secret.password_clear_finish(result)
                self.say(("Keyring test passed; disposable value removed." if verified else
                          "Keyring test cancelled or failed; disposable item cleanup finished.")
                         if removed else "Keyring cleanup failed; remove the prototype test item manually.")
            except GLib.Error:
                self.say("Keyring cleanup failed; remove the prototype test item manually.")
            self.keyring_cancel = None

        def looked_up(source, result, *unused):
            nonlocal verified
            try:
                verified = Secret.password_lookup_finish(result) == value
                self.say("Disposable value matched." if verified else "Keyring verification failed.")
            except GLib.Error:
                self.say("Keyring test cancelled or unavailable.")
            finally:
                clear()

        def stored(source, result, *unused):
            try:
                if not Secret.password_store_finish(result):
                    raise RuntimeError("Store failed")
                Secret.password_lookup(schema, attributes, self.keyring_cancel, looked_up)
            except (GLib.Error, RuntimeError):
                # Cancellation can race successful storage; always attempt exact-item cleanup.
                clear()

        Secret.password_store(schema, attributes, Secret.COLLECTION_DEFAULT,
                              "WhisperShortcut prototype test", value,
                              self.keyring_cancel, stored)

    def cancel_keyring(self):
        if self.keyring_cancel:
            self.keyring_cancel.cancel()
            self.say("Cancelling keyring test; cleanup will follow.")

    def request_quit(self):
        self.pending_toggle = False
        if not self.can_leave_text():
            return
        if self.state == "exporting":
            self.say("Another operation is active.")
            return
        if self.state == "transcribing":
            self.say("Cancel transcription before quitting.")
            return
        if self.keyring_cancel:
            self.cancel_keyring()
            self.say("Wait for keyring cleanup before quitting.")
            return
        if self.state in {"recording", "stopping"}:
            self.say("Stop or cancel recording before quitting.")
            return
        self.quit()

    def smoke_check(self):
        try:
            paintable = Gtk.WidgetPaintable.new(self.window)
            snapshot = Gtk.Snapshot()
            paintable.snapshot(snapshot, self.window.get_width(), self.window.get_height())
            node = snapshot.to_node()
            texture = self.window.get_renderer().render_texture(node, None)
            if not texture.save_to_png("/tmp/whisper-prototype-smoke.png"):
                raise RuntimeError("Screenshot failed")
            print("GTK window rendered; main-loop timer fired; no recording started.")
        except Exception as error:
            # Exception type only; avoid raw paths, device names and input.
            print("GTK smoke check failed: " + type(error).__name__, file=sys.stderr)
            self.exit_code = 1
        self.quit()
        return False

    def do_shutdown(self):
        self.pending_toggle = False
        if self.transcription_task:
            self.cancel_transcription()
        self.release_pipeline()
        Gtk.Application.do_shutdown(self)


if __name__ == "__main__":
    app = Demo()
    status = app.run(sys.argv)
    raise SystemExit(status or app.exit_code)
