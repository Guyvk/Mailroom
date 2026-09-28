"""Words out of a recording, on this Mac and nowhere else.

The phone form's red button records (asked for 2026-09-28): a web app
opened from the iPhone home screen gets no speech recogniser from iOS,
but it can record. The audio travels to Supabase with the entry, and
intake.pull() hands it here on collection. whisper.cpp does the listening,
locally — the recording of a stranger's voice goes to no service at all —
and ffmpeg turns the phone's AAC (or Chrome's WebM) into the 16 kHz WAV it
wants. Both are Homebrew installs; the model is a file under data/models.

Nothing here decides anything about a contact. It returns text, or raises
TranscribeError, and intake.py keeps the recording either way, so a
failure here never loses what someone said.
"""

import os
import shutil
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(ROOT, "data", "models")
# Multilingual "small": on this Mac's CPU, a minute of speech in well under
# a minute, and good enough on names and spelled-out addresses that base
# was not. MAILROOM_WHISPER_MODEL points at another file.
MODEL_NAME = "ggml-small.bin"
MODEL_URL = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"
             + MODEL_NAME)
TIMEOUT = 300
# Nudges the recogniser towards what people say into this form: it writes
# addresses and numbers the way they are meant rather than as prose.
PROMPT = ("My name is Ana Costa, my email is ana.costa@example.com, "
          "my number is +31 6 1234 5678, and I work at Luz Studio.")

EXTENSIONS = {"audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
              "audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mpeg": ".mp3",
              "audio/wav": ".wav"}


class TranscribeError(Exception):
    pass


def model_path():
    return os.environ.get("MAILROOM_WHISPER_MODEL") or os.path.join(
        MODEL_DIR, MODEL_NAME)


def _tool(name):
    return shutil.which(name) or next(
        (p for p in (f"/usr/local/bin/{name}", f"/opt/homebrew/bin/{name}")
         if os.path.exists(p)), None)


def ready():
    """None when it can transcribe, else what is missing, in words."""
    if not _tool("ffmpeg"):
        return "ffmpeg is not installed (brew install ffmpeg)"
    if not _tool("whisper-cli"):
        return "whisper.cpp is not installed (brew install whisper-cpp)"
    if not os.path.exists(model_path()):
        return f"the speech model is not downloaded ({model_path()})"
    return None


def extension(mime):
    return EXTENSIONS.get(str(mime or "").split(";")[0].strip().lower(), ".m4a")


def transcribe(data, mime):
    """The words in `data` (the recording's bytes), in whatever language
    was spoken. Raises TranscribeError with a reason a person can read."""
    missing = ready()
    if missing:
        raise TranscribeError(missing)
    with tempfile.TemporaryDirectory(prefix="mailroom-voice-") as tmp:
        src = os.path.join(tmp, "in" + extension(mime))
        wav = os.path.join(tmp, "in.wav")
        with open(src, "wb") as handle:
            handle.write(data)
        conv = subprocess.run(
            [_tool("ffmpeg"), "-nostdin", "-loglevel", "error", "-y",
             "-i", src, "-ar", "16000", "-ac", "1", wav],
            capture_output=True, text=True, timeout=TIMEOUT)
        if conv.returncode != 0 or not os.path.exists(wav):
            raise TranscribeError("the recording could not be opened: "
                                  + (conv.stderr or "").strip()[-200:])
        out = os.path.join(tmp, "out")
        run = subprocess.run(
            [_tool("whisper-cli"), "-m", model_path(), "-f", wav,
             "-l", "auto", "-nt", "-np", "-otxt", "-of", out,
             "-t", str(max(1, min(8, os.cpu_count() or 4))),
             "--prompt", PROMPT],
            capture_output=True, text=True, timeout=TIMEOUT)
        if run.returncode != 0 or not os.path.exists(out + ".txt"):
            raise TranscribeError("whisper.cpp could not read it: "
                                  + (run.stderr or "").strip()[-200:])
        with open(out + ".txt", encoding="utf-8", errors="replace") as handle:
            text = " ".join(handle.read().split())
    if not text or text.lower() in ("[blank_audio]", "[silence]"):
        raise TranscribeError("nothing was said in the recording")
    return text
