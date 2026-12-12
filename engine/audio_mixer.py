"""100% Copyright-Free Ambient Audio Mixer (STRICTLY ZERO MUSIC / ZERO INSTRUMENTS)."""

from __future__ import annotations

import math
import random
import struct
import subprocess
import wave
from pathlib import Path

from engine.config import SFX_DIR

ALLOWED_MOODS = ("space", "wind", "ocean", "rain", "whoosh")


def _ensure_procedural_sfx(mood: str) -> Path:
    """Ensure a 100% copyright-free procedural ambient WAV exists if user didn't add one."""
    mood = mood if mood in ALLOWED_MOODS else "space"
    mood_dir = SFX_DIR / mood
    mood_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(mood_dir.glob("*.wav"))
    if existing:
        return random.choice(existing)

    out_wav = mood_dir / f"{mood}_ambient.wav"
    sample_rate = 22050
    duration_sec = 12
    num_samples = sample_rate * duration_sec
    rng = random.Random(42)

    with wave.open(str(out_wav), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        last = 0.0
        frames = bytearray()
        for i in range(num_samples):
            white = rng.uniform(-1.0, 1.0)
            # Brown-ish noise filter for natural wind/ocean/space/rain texture
            last = (last + 0.03 * white) / 1.03
            lfo = 0.65 + 0.35 * math.sin(2.0 * math.pi * 0.18 * (i / sample_rate))
            sample = max(-0.95, min(0.95, last * 3.5 * lfo))
            frames.extend(struct.pack("<h", int(sample * 16000)))
        wf.writeframes(bytes(frames))
    return out_wav


def mix_voice_with_ambient(
    voice_mp3: Path,
    mood: str,
    total_duration: float,
    out_audio: Path,
) -> Path:
    """
    Mix narration with low-volume natural ambient SFX (zero music/instruments),
    randomized -ss offset, smooth fades, and -14 LUFS broadcast loudness normalization.
    """
    sfx_wav = _ensure_procedural_sfx(mood)
    ss_offset = round(random.uniform(0.0, 4.0), 2)
    fade_out_start = max(0.5, total_duration - 1.5)

    filter_complex = (
        f"[1:a]aloop=loop=-1:size=2e+09,atrim=0:{total_duration:.2f},"
        f"afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.2f}:d=1.5,"
        f"volume=0.14[amb];"
        f"[0:a][amb]amix=inputs=2:duration=first:dropout_transition=2,"
        f"loudnorm=I=-14:TP=-1.5:LRA=11[outa]"
    )

    out_audio.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(voice_mp3),
            "-ss",
            str(ss_offset),
            "-i",
            str(sfx_wav),
            "-filter_complex",
            filter_complex,
            "-map",
            "[outa]",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(out_audio),
        ],
        capture_output=True,
        check=True,
    )
    return out_audio
