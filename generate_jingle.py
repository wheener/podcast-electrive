"""
Erzeugt lizenzfreie Audio-Elemente für "electrive kompakt":
  - jingle.mp3: Intro-/Outro-Jingle (ca. 2,8s, E4-G4-B4-D5)
  - section_chime.mp3: Harmonischer Sektions-Übergang vor "Kurz gemeldet." (ca. 0,98s)
  - news_chime.mp3: Sanfter, ausklingender 2-Ton-Trenner zwischen News-Items (ca. 0,72s)
"""

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

SAMPLE_RATE = 44100


def _write_wav_from_notes(
    output_wav: Path,
    duration: float,
    notes: list[tuple[float, float, float, float]],
    peak_level: float = 0.65,
    fade_in_sec: float = 0.02,
    fade_out_sec: float = 0.25,
    decay_rate: float = 3.2,
) -> None:
    num_samples = int(SAMPLE_RATE * duration)
    samples = [0.0] * num_samples

    for start_t, length_t, freq, amp in notes:
        start_idx = int(start_t * SAMPLE_RATE)
        end_idx = min(num_samples, int((start_t + length_t) * SAMPLE_RATE))
        for i in range(start_idx, end_idx):
            t = (i - start_idx) / SAMPLE_RATE
            attack = min(1.0, t / max(0.005, fade_in_sec))
            decay = math.exp(-decay_rate * t)
            tone = (
                0.86 * math.sin(2.0 * math.pi * freq * t)
                + 0.11 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
                + 0.03 * math.sin(2.0 * math.pi * (freq * 3.0) * t)
            )
            samples[i] += amp * attack * decay * tone

    fade_in = int(fade_in_sec * SAMPLE_RATE)
    fade_out = int(fade_out_sec * SAMPLE_RATE)
    for i in range(num_samples):
        if i < fade_in and fade_in > 0:
            samples[i] *= 0.5 * (1.0 - math.cos(math.pi * (i / fade_in)))
        if fade_out > 0 and i >= num_samples - fade_out:
            progress = (i - (num_samples - fade_out)) / fade_out
            samples[i] *= 0.5 * (1.0 + math.cos(math.pi * progress))

    peak = max((abs(s) for s in samples), default=1.0)
    scale = (peak_level / peak) if peak > 0 else 1.0

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        buf = bytearray()
        for s in samples:
            val = max(-32767, min(32767, int(s * scale * 32767)))
            buf.extend(struct.pack("<h", val))
        wf.writeframes(bytes(buf))


def synthesize_electrive_jingle_wav(output_wav: Path) -> None:
    """Warmer, aufsteigender 4-Klang für Intro und Outro (2,8s)."""
    notes = [
        (0.00, 1.35, 329.63, 0.24),  # E4
        (0.22, 1.55, 392.00, 0.24),  # G4
        (0.44, 1.80, 493.88, 0.26),  # B4
        (0.68, 2.10, 587.33, 0.28),  # D5
    ]
    _write_wav_from_notes(
        output_wav, duration=2.8, notes=notes, peak_level=0.65, fade_in_sec=0.04, fade_out_sec=0.45, decay_rate=2.3
    )


def synthesize_section_chime_wav(output_wav: Path) -> None:
    """Harmonischer, ausklingender Sektions-Übergang vor "Kurz gemeldet." (0,98s)."""
    notes = [
        (0.00, 0.55, 329.63, 0.22),  # E4
        (0.14, 0.62, 392.00, 0.24),  # G4
        (0.28, 0.68, 493.88, 0.26),  # B4
        (0.40, 0.58, 587.33, 0.14),  # D5
    ]
    _write_wav_from_notes(
        output_wav, duration=0.98, notes=notes, peak_level=0.23, fade_in_sec=0.035, fade_out_sec=0.42, decay_rate=2.4
    )


def synthesize_news_chime_wav(output_wav: Path) -> None:
    """Sanfter, warm ausklingender 2-Ton-Trenner zwischen News-Items (0,72s)."""
    notes = [
        (0.00, 0.52, 392.00, 0.24),  # G4
        (0.13, 0.59, 493.88, 0.26),  # B4
    ]
    _write_wav_from_notes(
        output_wav, duration=0.72, notes=notes, peak_level=0.17, fade_in_sec=0.035, fade_out_sec=0.36, decay_rate=2.6
    )


def find_working_ffmpeg() -> str | None:
    candidates = []
    if shutil.which("ffmpeg"):
        candidates.append("ffmpeg")
    try:
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass

    for bin_path in candidates:
        try:
            res = subprocess.run([bin_path, "-version"], capture_output=True, text=True)
            if res.returncode == 0:
                return bin_path
        except (OSError, PermissionError):
            continue
    return None


def _encode_wav_to_mp3(ffmpeg_bin: str | None, wav_path: Path, mp3_path: Path) -> None:
    if not ffmpeg_bin:
        print(f"Hinweis: ffmpeg lokal nicht ausführbar - {wav_path.name} wird behalten.")
        return
    res = subprocess.run(
        [
            ffmpeg_bin, "-y", "-i", str(wav_path),
            "-ar", "44100", "-ab", "128k", "-codec:a", "libmp3lame", str(mp3_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        wav_path.unlink(missing_ok=True)
        print(f"Audio-Asset erstellt: {mp3_path}")


def main() -> None:
    ffmpeg_bin = find_working_ffmpeg()
    assets = [
        (Path("jingle.wav"), Path("jingle.mp3"), synthesize_electrive_jingle_wav),
        (Path("section_chime.wav"), Path("section_chime.mp3"), synthesize_section_chime_wav),
        (Path("news_chime.wav"), Path("news_chime.mp3"), synthesize_news_chime_wav),
    ]
    for wav_p, mp3_p, synth_fn in assets:
        synth_fn(wav_p)
        _encode_wav_to_mp3(ffmpeg_bin, wav_p, mp3_p)


if __name__ == "__main__":
    main()
