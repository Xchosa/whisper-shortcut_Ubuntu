"""Pinned CTranslate2 snapshots from the faster-whisper model registry."""
import sys
from huggingface_hub import snapshot_download

MODELS = {
    "base": ("Systran/faster-whisper-base", "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"),
    "small": ("Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120"),
    "medium": ("Systran/faster-whisper-medium", "08e178d48790749d25932bbc082711ddcfdfbc4f"),
    "large-v3-turbo": ("mobiuslabsgmbh/faster-whisper-large-v3-turbo",
                       "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"),
}

if __name__ == "__main__":
    repo, revision = MODELS[sys.argv[1]]
    snapshot_download(repo, revision=revision, local_dir="/models/whisper",
                      allow_patterns=["model.bin", "config.json", "tokenizer.json",
                                      "vocabulary.*", "preprocessor_config.json"])
