"""Train the personal "Hey Chatha" wake word from data/wake/ (see record_wake.py).

    .venv\\Scripts\\python.exe tools\\train_wake.py

Uses openWakeWord's own feature extractor (the same melspectrogram + speech
embedding the "Hey Jarvis" model runs on) and fits a small classifier on top.
Output: models/hey_chatha_personal.pkl (git-ignored: it is built from your
voice). It also sets "personal_wake_model" in config/api_keys.json, so the next
start listens for it. "Hey Jarvis" keeps working beside it.
"""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

SR = 16000
WIN = 16                 # embedding frames per decision (~1.3 s), as openWakeWord
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "wake"
OUT = ROOT / "models" / "hey_chatha_personal.pkl"
CFG = ROOT / "config" / "api_keys.json"
rng = np.random.default_rng(7)


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)


def _clip(x: np.ndarray) -> np.ndarray:
    return np.clip(x, -32768, 32767).astype(np.int16)


def windows_last(features, clips: list[np.ndarray], tail: int = 1) -> np.ndarray:
    """Embeddings for each clip; keep the last `tail` windows of WIN frames."""
    n = max(len(c) for c in clips)
    batch = np.stack([np.pad(c, (n - len(c), 0)) for c in clips]).astype(np.int16)
    emb = features.embed_clips(batch, batch_size=32)          # (N, frames, 96)
    out = []
    for e in emb:
        for k in range(tail):
            end = e.shape[0] - k
            if end - WIN >= 0:
                out.append(e[end - WIN:end].reshape(-1))
    return np.asarray(out, dtype=np.float32)


# Sounds-alike phrases the model must learn to ignore. Spoken by Windows'
# built-in voices into data/wake/negative_tts/ once (no download, no internet).
_NEAR_MISSES = [
    "hey chad", "hey charlie", "hey chap", "hey that", "hey jack", "hey chef",
    "chat with me", "a cup of chaya", "chathal", "hey chatbot", "hey Shasta",
    "check that chart", "hey Jarvis", "hey Siri", "okay Google", "hey there",
    "catch up", "the chapter", "what's up", "hey Chandu", "hey Chetta",
    "hey Tata", "hey sathya", "chatter", "a chat app", "hey Kutty",
    "open YouTube please", "what time is it", "play some music", "send a message",
    "I was talking to my friend about the match yesterday",
    "can you check my email and tell me what is new",
    "let us go for a walk in the evening",
]


def _tts_negatives(folder: Path) -> None:
    if folder.exists() and any(folder.glob("*.wav")):
        return
    folder.mkdir(parents=True, exist_ok=True)
    import subprocess
    lines = "\n".join(_NEAR_MISSES).replace("'", "")
    ps = f"""
Add-Type -AssemblyName System.Speech
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$lines = @'
{lines}
'@ -split "`n"
$i = 0
foreach ($v in ($s.GetInstalledVoices() | ForEach-Object {{ $_.VoiceInfo.Name }})) {{
  foreach ($r in -2,1,4) {{
    $s.SelectVoice($v); $s.Rate = $r
    $s.SetOutputToWaveFile("{folder}\\tts_$i.wav", $fmt)
    foreach ($l in $lines) {{ $s.Speak($l.Trim()) }}
    $i++
  }}
}}
$s.SetOutputToNull()
"""
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=600,
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        print(f"made sounds-alike negatives: {len(list(folder.glob('*.wav')))} files")
    except Exception as e:
        print(f"(no sounds-alike negatives: {e})")


def main() -> None:
    from openwakeword.utils import AudioFeatures
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import train_test_split
    import joblib

    pos_files = sorted((DATA / "positive").glob("*.wav"))
    _tts_negatives(DATA / "negative_tts")
    neg_files = sorted((DATA / "negative").glob("*.wav")) + sorted((DATA / "negative_tts").glob("*.wav"))
    if len(pos_files) < 20 or not neg_files:
        sys.exit("Need at least 20 positive clips and some negative audio. "
                 "Run tools/record_wake.py first.")

    neg_audio = np.concatenate([_read(f) for f in neg_files])
    lead = np.zeros(SR, np.float32)                  # 1 s before the word, as when streaming

    def noise(n: int, gain: float) -> np.ndarray:
        s = rng.integers(0, max(1, len(neg_audio) - n))
        return neg_audio[s:s + n] * gain

    # Positives: each clip plain, louder, softer and over background audio.
    pos = []
    for f in pos_files:
        x = np.concatenate([lead, _read(f)])
        pos.append(_clip(x))
        pos.append(_clip(x * 1.6))
        pos.append(_clip(x * 0.5))
        pos.append(_clip(x + noise(len(x), 0.4)))
        pos.append(_clip(x + noise(len(x), 0.8)))
    # Negatives: 3 s slices of everything that is NOT the wake word.
    step, size = SR // 2, 3 * SR
    neg = [_clip(neg_audio[i:i + size]) for i in range(0, len(neg_audio) - size, step)]

    print(f"positive clips {len(pos_files)} (x5 augmented), negative slices {len(neg)}")
    feats = AudioFeatures(inference_framework="onnx")
    Xp = windows_last(feats, pos, tail=3)
    Xn = windows_last(feats, neg, tail=4)
    X = np.vstack([Xp, Xn])
    y = np.concatenate([np.ones(len(Xp)), np.zeros(len(Xn))])
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, random_state=1, stratify=y)

    clf = LogisticRegression(max_iter=3000, class_weight="balanced")
    clf.fit(Xtr, ytr)
    p = clf.predict_proba(Xte)[:, 1]

    # Threshold: the lowest that lets through (almost) no negative windows.
    neg_scores = np.sort(p[yte == 0])
    thr = float(max(0.7, neg_scores[int(len(neg_scores) * 0.999)] + 0.1)) if len(neg_scores) else 0.8
    thr = min(thr, 0.95)
    recall = float((p[yte == 1] >= thr).mean())
    false_pos = float((p[yte == 0] >= thr).mean())
    print(f"threshold {thr:.2f}  |  caught {recall * 100:.0f}% of 'Hey Chatha'  |  "
          f"false alarms {false_pos * 100:.2f}% of other audio")

    clf.fit(X, y)                                   # final model on everything
    OUT.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"clf": clf, "threshold": thr, "win": WIN, "label": "Hey Chatha"}, OUT)
    print(f"saved {OUT}")

    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
        cfg["personal_wake_model"] = str(OUT.relative_to(ROOT)).replace("\\", "/")
        CFG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        print("config updated: restart Kuttichathan, then say 'Hey Chatha'.")
    except Exception as e:
        print(f"could not update config ({e}); add \"personal_wake_model\": "
              f"\"models/hey_chatha_personal.pkl\" to config/api_keys.json")
    if recall < 0.8:
        print("Tip: record more clips (run record_wake.py again) and retrain.")


if __name__ == "__main__":
    main()
