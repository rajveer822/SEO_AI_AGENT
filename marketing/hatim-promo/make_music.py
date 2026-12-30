"""Original 15s promo bed. Not a commercial song."""
import math
import struct
import wave
from pathlib import Path

OUT = Path(__file__).resolve().parent / "assets" / "promo-bed.wav"
RATE = 44100
DURATION = 15.0
BPM = 112
BEAT = 60.0 / BPM


def env(t, attack=0.01, release=0.12, length=0.18):
    if t < 0 or t > length:
        return 0.0
    if t < attack:
        return t / attack
    if t > length - release:
        return max(0.0, (length - t) / release)
    return 1.0


def tone(freq, t, length, attack=0.01, release=0.1):
    return math.sin(2 * math.pi * freq * t) * env(t, attack, release, length)


def noise(i):
    x = math.sin(i * 12.9898) * 43758.5453
    return (x - math.floor(x)) * 2 - 1


def sample(i):
    t = i / RATE
    beat_pos = t / BEAT
    beat_i = int(beat_pos)
    local = (beat_pos - beat_i) * BEAT

    kick = 0.0
    if beat_i % 2 == 0:
        kick_freq = 92 * math.exp(-local * 18)
        kick = math.sin(2 * math.pi * kick_freq * local) * math.exp(-local * 10) * 0.72

    hat = 0.0
    hat_local = local if (beat_i % 1 == 0) else local
    if local < 0.05:
        hat = noise(i) * math.exp(-local * 55) * (0.16 if beat_i % 2 else 0.1)

    clap = 0.0
    if beat_i % 4 == 2 and local < 0.08:
        clap = noise(i + 17) * math.exp(-local * 28) * 0.22

    bass_notes = [55.00, 55.00, 65.41, 73.42, 55.00, 82.41, 73.42, 65.41]
    bass_freq = bass_notes[beat_i % len(bass_notes)]
    bass = math.sin(2 * math.pi * bass_freq * t) * 0.22
    bass += math.sin(2 * math.pi * bass_freq * 2 * t) * 0.06

    chords = [
        (220.00, 261.63, 329.63),
        (196.00, 246.94, 293.66),
        (174.61, 220.00, 261.63),
        (196.00, 246.94, 329.63),
    ]
    chord = chords[(beat_i // 4) % len(chords)]
    pad = 0.0
    for freq in chord:
        pad += math.sin(2 * math.pi * freq * t) * 0.045
        pad += math.sin(2 * math.pi * freq * 2 * t) * 0.015

    melody_notes = [440.00, 523.25, 587.33, 659.25, 587.33, 523.25, 493.88, 440.00]
    mel_len = BEAT * 0.85
    mel = tone(melody_notes[beat_i % len(melody_notes)], local, mel_len, 0.01, 0.16) * 0.11

    fade = 1.0
    if t < 0.25:
        fade = t / 0.25
    if t > DURATION - 0.7:
        fade = max(0.0, (DURATION - t) / 0.7)

    value = (kick + hat + clap + bass + pad + mel) * fade * 0.78
    return max(-1.0, min(1.0, value))


def main():
    frames = int(RATE * DURATION)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUT), "w") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        data = bytearray()
        for i in range(frames):
            s = int(sample(i) * 32767)
            data += struct.pack("<hh", s, s)
        wav.writeframes(data)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
