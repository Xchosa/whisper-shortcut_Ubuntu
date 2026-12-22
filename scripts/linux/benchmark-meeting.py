"""Compare pinned models in disposable offline containers on one German minute."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps/linux/prototype"))
from meeting import MINUTE, read_minute, wav_bytes

# The only output is aggregate metrics. Neither the reference nor recognized
# words pass through command-line arguments, Docker logs or the build context.
RUN = r"""
import json, re, sys, time
from server import load_model, recognize
reference = json.loads(sys.stdin.buffer.readline())
audio = sys.stdin.buffer.read()
model = load_model()
start = time.monotonic()
text, retried = recognize(model, audio, "")
elapsed = time.monotonic() - start
def words(s):
    return re.findall(r"\w+", s.casefold())
actual = words(text or "")
metrics = dict(seconds=round(elapsed, 2), words=len(actual), retried=retried,
               unresolved=text is None)
expected = words(reference)
if expected:
    row = list(range(len(actual)+1))
    for i, word in enumerate(expected, 1):
        prior, row = row, [i]
        for j, other in enumerate(actual, 1):
            row.append(min(row[-1]+1, prior[j]+1, prior[j-1]+(word != other)))
    metrics["word_error_percent"] = round(100 * row[-1]/len(expected), 1)
print(json.dumps(metrics))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, help="16 kHz, mono, 16-bit PCM, at least 60 s")
    parser.add_argument("--reference", type=Path, help="UTF-8 reference for first minute")
    parser.add_argument("--models", nargs="+", choices=["base", "small", "medium", "large-v3-turbo"],
                        default=["small", "medium", "large-v3-turbo"])
    args = parser.parse_args()
    pcm, _ = read_minute(args.wav, 0, True)
    if len(pcm) != 2 * MINUTE:
        parser.error("Provide at least 60 seconds of audio.")
    reference = args.reference.read_text(encoding="utf-8") if args.reference else ""
    data = json.dumps(reference).encode() + b"\n" + wav_bytes(pcm)
    failed = False
    for model in args.models:
        tag = "ws-bench:" + model
        name = "ws-bench-" + uuid.uuid4().hex
        try:
            subprocess.run(["docker", "build", "-q", "--build-arg", "MODEL="+model, "-t", tag,
                            str(ROOT / "apps/linux/services/transcription")], check=True,
                           stdout=subprocess.DEVNULL)
            result = subprocess.run(["docker", "run", "--name", name, "--rm", "--network=none",
                                     "--log-driver=none", "--cpus=3", "--memory=4g", "-i",
                                     tag, "python", "-c", RUN],
                                    input=data, capture_output=True, timeout=360, check=True)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
            if isinstance(error, KeyboardInterrupt):
                raise
            print(model, "timeout", flush=True)
            failed = True
            continue
        except subprocess.CalledProcessError as error:
            print(model, "failed, exit", error.returncode, flush=True)
            failed = True
            continue
        metrics = json.loads(result.stdout)
        # A new minute becomes available at t=60,120,...,3600.
        seconds = metrics["seconds"]
        metrics["estimated_live_tail_min"] = round((seconds + 59*max(0, seconds-60))/60, 2)
        print(model, json.dumps(metrics), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
