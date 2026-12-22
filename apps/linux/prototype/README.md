# Ubuntu transcription prototype

Record locally, explicitly transcribe through a small CPU container, then display
save, reopen, export and copy the transcript. This is a development prototype, not full Mac parity.

## Start on Ubuntu 24.04 / GNOME

```bash
bash scripts/linux/start-local-transcription.sh
bash scripts/linux/run-prototype.sh
# German UI, independent of installed system locales:
LANGUAGE=de bash scripts/linux/run-prototype.sh
```

The first command builds the model image and waits for health. Initial build
requires Internet for Python packages and public model weights. Subsequent model
loads use the pinned weights inside the image with Hugging Face offline mode;
audio inference uses the local CPU and requires no API key. The container has a
normal Docker bridge (not an egress firewall), and publishes only
`127.0.0.1:8765`. The GUI handles the microphone; no audio device or personal
folder is mounted into the container.

### German meetings

Select your microphone and the monitor of the output used by your conference.
Use headphones to reduce echo. Click **Start German meeting** to record both
sources and start local processing. This button requires local mode. Every
complete minute is transcribed in order on one worker. **Stop and finalize**
finishes the last fragment and displays the saved result. During capture the
status shows completed minutes; after Stop it shows progress and, when enough
timing data exists, approximate remaining seconds. The container is capped at
three CPUs. The target of under 15 minutes after a one-hour call needs testing
under actual call load on the target laptop.

The app writes one growing 16 kHz mono PCM WAV (about 230 MB per two hours).
Minute boundaries can split words. The audio is mixed; no speaker labels.
Completed minute texts are checkpointed in private history. After interruption,
open the entry and click **Transcribe recording (local CPU)** to resume. Matching
audio, model and dictionary reuse their checkpoints. Recovery also supports
GStreamer 1.24's unfinished standard PCM header; arbitrary damage or unwritten
audio cannot be recovered. **Cancel operation during recording discards the
recording and checkpoints**. Cancelling after Stop during transcription keeps them.

German is fixed for all local recordings. Optionally put space- or newline-separated
terms in `dictionary.txt` next to `history.sqlite3` (UTF-8, max 180 bytes).
These hints go only to the local model. Excessive word or phrase repetitions
trigger one extra pass on that minute. Persistent loops are marked with the
minute start and `unverständlich`; the WAV is retained for playback until entry
deletion. Entirely empty results remain retryable. Silence within meetings is skipped.

### Manual transcription

1. Select a microphone source and click **Record microphone**.
2. Click **Stop and finalize** and wait until the recording is saved.
3. Click **Transcribe recording (local CPU)**.
4. Read the **Transcript** field; **Copy transcript** copies it explicitly.

Outside the explicit meeting mode, no transcription starts on launch, Stop, or playback. During
transcription, Cancel stops the UI operation, attempts to close the connection,
and retains the WAV for retry. The model may finish its already-started CPU work
before becoming available for another request. No automatic cloud fallback or
network retry is performed. Delete an entry explicitly through the history controls.

The default multilingual `small` model is configured for German; recording
quality and recognition accuracy still need evaluation on your own speech. It
uses faster-whisper 1.2.1 / CPU INT8, with PyAV 16.0.1 pinned for compatibility.
The Docker build decodes a synthetic WAV so incompatible decoder updates fail
before deployment. Model revisions are pinned in `weights.py`.

## Current limits and privacy

- Local: app WAV recordings including two-hour meetings, one minute per request,
  240 s socket timeout and 12 h overall deadline. Cloud: five minutes and 20 MiB max.
- Transcripts and recording metadata are stored in a private SQLite database at
  `$XDG_DATA_HOME/whispershortcut/history.sqlite3`, or
  `~/.local/share/whispershortcut/history.sqlite3` when XDG_DATA_HOME is unset.
  App/recording directories use mode 0700; database/audio/export files use 0600.
  These are local plaintext files, protected by OS permissions, not encryption.
- Successful transcription saves the text before deleting its audio (except review markers). Failed,
  cancelled-transcription and untranscribed recordings remain across restarts,
  including when a new recording starts. There is no automatic expiry or pruning.
  Explicit cancellation of an active capture discards that unfinished recording.
- Startup restores the latest entry and marks interrupted operations. Incomplete
  WAV headers after a capture failure/crash may prevent playback/transcription;
  retaining a file is not a guarantee that damaged audio can be repaired.
- History is shown in pages of 100 summaries. Select a row and click **Open
  selected** to display its text or load its retained audio for **Transcribe**.
  Choosing a dropdown row alone does not change the currently opened transcript.
- **Export transcript** writes the displayed text as UTF-8 to a chosen local
  file. **Delete selected** confirms deletion of that history entry and any audio;
  **Delete recording** confirms deletion of the currently opened entry, including
  its saved transcript. Deletion does not remove separately exported files and
  does not promise forensic secure erasure.
- If saving fails, the result remains visible and its audio is kept. **Retry saving
  transcript** retries the database write. A successful export also allows leaving
  the result; this does not put the exported text into history automatically.
  Copy alone does not remove the unsaved-result guard.
- `WHISPER_SHORTCUT_DATA_DIR=/absolute/private/test-directory` overrides the data
  root for isolated development. Use a dedicated directory. Unknown future
  database schema versions are refused without replacing existing contents.
- Never kill a recording to refresh code. Small SQLite operations currently run
  on GTK with a 100 ms database-lock timeout; export uses a worker thread. A very
  slow filesystem can still delay metadata operations in this prototype.
- The local service processes audio in memory, logs neither content nor requests,
  and receives no OpenRouter key. Service access is limited to host loopback;
  processes on the same computer can still access it.

## Configuration

Local mode works without an env file. Optional development settings:

```dotenv
TRANSCRIPTION_PROVIDER=local
LOCAL_TRANSCRIPTION_URL=http://127.0.0.1:8765
LOCAL_TRANSCRIPTION_MODEL=small
```

The run script resolves `env/.env` in the main checkout even from a worktree;
`WHISPER_SHORTCUT_ENV_FILE` can select another file. Actual process variables
win over file values. This parser supports simple `KEY=value`, quotes, comments
and `export`; it never sources shell code or expands variables. Real files stay
ignored. `env/.env.example` contains placeholders only.

Existing explicit `base` settings still select that model. After changing models,
rerun `start-local-transcription.sh` when idle and launch the app with the same
configuration. The initial build downloads only the selected model.

### Local benchmark

```bash
python3 scripts/linux/benchmark-meeting.py /path/to/meeting.wav
# Optional reference: exact words of the first minute (UTF-8)
python3 scripts/linux/benchmark-meeting.py /path/to/meeting.wav --models base small --reference /path/to/reference.txt
```

Use a representative minute of 16 kHz mono PCM16 speech. By default the script
builds separate `small`, `medium` and `large-v3-turbo` images (several GB of
downloads and disk space). Audio and reference enter only disposable offline
containers via stdin. The running app service is untouched. Output includes
inference time excluding model loading, word count, retry and unresolved flags,
optional case-insensitive word error rate, and estimated minutes left after a
60-minute call if all minutes cost the same. A silent sample or a low word count
can give misleading timings. Measure under typical conference load.

OpenRouter is an **explicit optional alternative**, not live-validated here:

```dotenv
TRANSCRIPTION_PROVIDER=openrouter
OPENROUTER_API_KEY=your_actual_key
OPENROUTER_TRANSCRIPTION_MODEL=openai/whisper-large-v3-turbo
OPENROUTER_GENERATION_MODEL=openrouter/free
```

Cloud mode sends audio to OpenRouter and may incur charges. The generation model
is never used for audio. Changing between local/cloud while the app is open
updates the displayed provider and requires a fresh Transcribe click before any
request. Production keyring settings are future work; env is development input.
No real credential is printed or copied into the worktree/container.

## Dependencies and checks

Use `/usr/bin/python3` (Ubuntu Python 3.12). The GUI needs distro GI libraries:

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-gstreamer-1.0 \
  gir1.2-gst-plugins-base-1.0 gir1.2-secret-1 gstreamer1.0-tools \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good
```

Package installation is explicit, not performed by the scripts. Docker Compose
is required for local inference. The probe/headless tests need only stdlib Python;
tests fake the model and never download weights or make external API requests.

```bash
bash scripts/linux/probe-desktop.sh --json
bash scripts/linux/test.sh
bash scripts/linux/run-prototype.sh --smoke-test
# Synthetic history/restart/export/delete desktop check in an isolated data root:
/usr/bin/python3 scripts/linux/tests/check-history-desktop.py
# Synthetic GStreamer capture, interrupted WAV and GTK meeting lifecycle:
/usr/bin/python3 scripts/linux/tests/check-meeting-wav.py
/usr/bin/python3 scripts/linux/tests/check-meeting-desktop.py
```

The smoke check refuses to replace an existing instance. Quit normally before a
separate smoke run. It renders its own window without starting microphone/cloud
operations and writes a temporary screenshot. English/German labels use a narrow
singular PO reader for the prototype; production will use compiled gettext.

## Other desktop controls

System/combined capture and playback remain available. Test monitor sources,
headphones, silence and device loss separately; a microphone-only result does
not establish complete meeting support. The disposable keyring button tests
only a synthetic value, not production credentials. Wait for cleanup before Quit.

GNOME on the tested machine lacks the GlobalShortcuts portal. After dictation
works, create a custom shortcut manually in GNOME Settings, bound to:

```text
bash /absolute/path/to/repo/scripts/linux/run-prototype.sh --toggle-recording
```

It targets one application instance and waits for microphone discovery on cold
start. It starts/stops recording, not automatic cloud transcription or typing.
Clipboard/manual paste is the supported baseline on Wayland.

## Stop the local service

When no transcription is in progress:

```bash
docker compose -f compose.local.yaml stop transcription
```

Do not stop unrelated Docker projects. Build/run commands use the separate
`whispershortcut-local-stt` Compose project.
