"""`python -m jarvis.prefetch`: the one-time downloads, done now instead of on first use.

JARVIS needs three small model sets besides the Ollama chat model. Each downloads once (needs internet) and then works
fully offline:  speech recognition (Whisper base.en, ~145 MB), the voice (Piper, ~63 MB), the wake word (~4 MB).
Run this once while online and JARVIS never needs the network again for voice (see `python -m jarvis.doctor`).

    python -m jarvis.prefetch            everything that is missing
    python -m jarvis.prefetch --stt      only speech recognition   (also --voice, --wake)
"""

import argparse
import sys
import time

from jarvis.core.config import get_settings
from jarvis.core.errors import JarvisError


def prefetch(settings, stt: bool, voice: bool, wake: bool, say=print) -> int:
    from jarvis.services.stt import SpeechToText
    from jarvis.services.tts import TextToSpeech
    from jarvis.services.wakeword import WakeWord

    failures = 0

    def step(name: str, present, fetch) -> None:
        nonlocal failures
        if present():
            say(f"  already downloaded: {name}")
            return
        say(f"  downloading {name} ...")
        t0 = time.perf_counter()
        try:
            fetch()
            say(f"  done: {name} ({time.perf_counter() - t0:.0f} s)" if present() else f"  FAILED: {name} (nothing was saved; are you online?)")
            failures += 0 if present() else 1
        except (JarvisError, OSError, ValueError) as exc:
            say(f"  FAILED: {name}: {getattr(exc, 'message', type(exc).__name__)}")
            failures += 1

    if stt:
        s = SpeechToText(settings, None)
        step(f"speech recognition model ({settings.stt_model})", s._model_downloaded, s._get_model)
    if voice and settings.tts_enabled:
        t = TextToSpeech(settings, None)
        step(f"voice ({settings.tts_voice})", lambda: settings.tts_voice in t.installed_voices(), lambda: t._get_engine(settings.tts_voice))
    if wake and settings.wake_enabled:
        w = WakeWord(settings, None)
        step(f"wake-word models ({settings.wake_model})", w.files_present, lambda: w.open_session(None).close())
    return failures


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m jarvis.prefetch")
    ap.add_argument("--stt", action="store_true")
    ap.add_argument("--voice", action="store_true")
    ap.add_argument("--wake", action="store_true")
    a = ap.parse_args(argv)
    everything = not (a.stt or a.voice or a.wake)
    s = get_settings()
    print("Downloading the one-time speech models (internet needed once):")
    failed = prefetch(s, a.stt or everything, a.voice or everything, a.wake or everything)
    print("All set: voice now works offline." if not failed else f"{failed} download(s) failed. Check your connection and run this again.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
