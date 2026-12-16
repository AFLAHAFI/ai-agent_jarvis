"""Record your own "Hey Chatha" samples for the personal wake word.

    .venv\\Scripts\\python.exe tools\\record_wake.py

About 10 minutes, all on this laptop. Files go to data/wake/ (git-ignored:
it is your voice, it never leaves this PC). Then run tools/train_wake.py.

Part 1: 40 times, after the beep, say "Hey Chatha" (vary it: normal, soft,
        loud, fast, from a bit further away).
Part 2: 3 short sessions WITHOUT the wake word: talk normally, room quiet,
        music or a video playing. These teach it what is NOT the wake word.
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

SR = 16000
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "wake"
POS = OUT / "positive"
NEG = OUT / "negative"
N_POS = 40
POS_SECONDS = 2.0
NEG_SESSIONS = [
    ("talk", 60, "Talk normally for 1 minute: Malayalam, English, anything. "
                 "Also say words like 'chat', 'chaya', 'chathal', 'hey there'. "
                 "Do NOT say 'Hey Chatha'."),
    ("quiet", 40, "Stay quiet for 40 seconds (normal room noise: fan, typing)."),
    ("media", 60, "Play music or a YouTube video out loud for 1 minute."),
]


def _beep() -> None:
    t = np.arange(int(SR * 0.12)) / SR
    sd.play((0.25 * np.sin(2 * np.pi * 880 * t)).astype(np.float32), SR)
    sd.wait()


def _record(seconds: float) -> np.ndarray:
    a = sd.rec(int(SR * seconds), samplerate=SR, channels=1, dtype="int16")
    sd.wait()
    return a[:, 0]


def _save(path: Path, pcm: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.astype(np.int16).tobytes())


def main() -> None:
    print(__doc__)
    input("Press Enter to start part 1 ... ")
    start = len(list(POS.glob("*.wav"))) if POS.exists() else 0
    i = 0
    while i < N_POS:
        print(f"  [{i + 1}/{N_POS}] beep -> say 'Hey Chatha'", end="", flush=True)
        time.sleep(0.6)
        _beep()
        pcm = _record(POS_SECONDS)
        peak = int(np.abs(pcm).max())
        if peak < 800:
            print("   (too quiet, again)")
            continue
        _save(POS / f"hey_chatha_{start + i:03d}.wav", pcm)
        print("   ok")
        i += 1
        time.sleep(0.4)

    for name, secs, hint in NEG_SESSIONS:
        print(f"\nPart 2 - {name}: {hint}")
        input("Press Enter, then begin ... ")
        _beep()
        pcm = _record(secs)
        _save(NEG / f"{name}_{int(time.time())}.wav", pcm)
        print("  saved")

    print(f"\nDone. Now run:\n  .venv\\Scripts\\python.exe tools\\train_wake.py")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped. Recorded files are kept; run again to add more.")
