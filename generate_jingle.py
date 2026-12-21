"""
Erzeugt lizenzfreie Audio-Elemente für "electrive kompakt":
  - jingle.mp3: Clean-Tech EV-Startup-Chime / Marimba + Sub-Bass (ca. 3,0s, Aadd9, Stereo)
    (benötigt lokal numpy + scipy für den Raumhall und die Filterung)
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
    """Clean-Tech EV-Startup-Chime in Aadd9 (Marimba/Glas + Sub-Bass + mono-sicherer Hall, 3,0s)."""
    import numpy as np
    from scipy import signal

    duration = 3.0
    n_total = int(SAMPLE_RATE * duration)
    mix = np.zeros((n_total, 2), dtype=np.float64)

    def butter_lowpass(x: np.ndarray, cutoff_hz: float, order: int = 2) -> np.ndarray:
        wn = min(0.95, max(0.001, cutoff_hz / (0.5 * SAMPLE_RATE)))
        sos = signal.butter(order, wn, btype="low", output="sos")
        return signal.sosfilt(sos, x, axis=0)

    def pan_stereo(mono: np.ndarray, pan: float = 0.0) -> np.ndarray:
        angle = (float(np.clip(pan, -1.0, 1.0)) + 1.0) * (np.pi / 4.0)
        return np.stack([mono * np.cos(angle), mono * np.sin(angle)], axis=1)

    def comb_filter(x: np.ndarray, delay_samples: int, feedback: float, damp: float = 0.30) -> np.ndarray:
        y = np.zeros_like(x, dtype=np.float64)
        buf = np.zeros(delay_samples, dtype=np.float64)
        idx = 0
        lp = 0.0
        one_minus_damp = 1.0 - damp
        for i in range(len(x)):
            out = buf[idx]
            lp = out * one_minus_damp + lp * damp
            buf[idx] = x[i] + lp * feedback
            y[i] = out
            idx = 0 if idx + 1 >= delay_samples else idx + 1
        return y

    def allpass_filter(x: np.ndarray, delay_samples: int, gain: float = 0.5) -> np.ndarray:
        b = np.zeros(delay_samples + 1, dtype=np.float64)
        a = np.zeros(delay_samples + 1, dtype=np.float64)
        b[0] = -gain
        b[delay_samples] = 1.0
        a[0] = 1.0
        a[delay_samples] = -gain
        return signal.lfilter(b, a, x)

    def marimba_glass_note(freq: float, vel: float, length_sec: float) -> np.ndarray:
        n = int(SAMPLE_RATE * length_sec)
        t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
        attack = 1.0 - np.exp(-t / 0.0010)
        body_decay = 0.48 + 0.36 * (440.0 / max(180.0, freq)) ** 0.50
        mono = (
            0.78 * attack * np.exp(-t / body_decay) * np.sin(2.0 * np.pi * freq * t)
            + 0.14 * attack * np.exp(-t / (body_decay * 0.42)) * np.sin(2.0 * np.pi * (2.0 * freq) * t)
            + 0.16 * attack * np.exp(-t / 0.090) * np.sin(2.0 * np.pi * (4.0 * freq) * t)
            + 0.08 * attack * np.exp(-t / 0.025) * np.sin(2.0 * np.pi * (2.76 * freq) * t)
        )
        return mono * vel

    def sub_pad_note(freq: float, amp: float, length_sec: float) -> np.ndarray:
        n = int(SAMPLE_RATE * length_sec)
        t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
        fade_in = int(SAMPLE_RATE * 0.180)
        env = np.exp(-t / 1.45)
        if 0 < fade_in < n:
            env[:fade_in] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(fade_in) / fade_in))
        tri = signal.sawtooth(2.0 * np.pi * freq * t, width=0.5)
        return (0.76 * np.sin(2.0 * np.pi * freq * t) + 0.24 * tri) * env * amp

    def add_stereo(note_stereo: np.ndarray, start_sec: float) -> None:
        s = int(SAMPLE_RATE * start_sec)
        e = min(n_total, s + len(note_stereo))
        if s < n_total:
            mix[s:e] += note_stereo[: e - s]

    notes = [
        (0.040, 220.00, 0.58, 1.80, -0.10),  # A3
        (0.040, 329.63, 0.64, 1.85, 0.06),   # E4
        (0.200, 493.88, 0.68, 1.90, 0.10),   # B4
        (0.360, 554.37, 0.74, 1.95, -0.06),  # C#5
        (0.560, 659.25, 0.80, 2.25, 0.08),   # E5
        (0.560, 880.00, 0.42, 2.25, 0.14),   # A5
    ]
    for start_t, freq, vel, length_t, pan in notes:
        add_stereo(pan_stereo(marimba_glass_note(freq, vel, length_t), pan), start_t)

    pad_len = duration - 0.50
    pad_mono = (
        sub_pad_note(110.00, 0.44, pad_len)    # A2
        + sub_pad_note(164.81, 0.28, pad_len)  # E3
        + sub_pad_note(220.00, 0.22, pad_len)  # A3
    )
    add_stereo(butter_lowpass(pan_stereo(pad_mono, 0.0), 550.0, order=2), 0.50)

    # Mono-sicherer Raumhall (identische Polarität L/R)
    mono_in = 0.5 * (mix[:, 0] + mix[:, 1])
    early_l = np.zeros(n_total, dtype=np.float64)
    early_r = np.zeros(n_total, dtype=np.float64)
    for ms, gl, gr in [(11.3, 0.28, 0.20), (17.9, 0.18, 0.26), (26.4, 0.20, 0.16), (34.7, 0.14, 0.19)]:
        d = int(SAMPLE_RATE * ms / 1000.0)
        if d < n_total:
            early_l[d:] += mono_in[: n_total - d] * gl
            early_r[d:] += mono_in[: n_total - d] * gr

    pre_d = int(SAMPLE_RATE * 0.014)
    tail_in = np.zeros(n_total, dtype=np.float64)
    if pre_d < n_total:
        tail_in[pre_d:] = mono_in[: n_total - pre_d]

    rev_l = np.zeros(n_total, dtype=np.float64)
    rev_r = np.zeros(n_total, dtype=np.float64)
    for ml, mr in zip([29.7, 37.1, 41.1, 43.7], [31.1, 38.3, 42.3, 45.1]):
        rev_l += comb_filter(tail_in, int(SAMPLE_RATE * ml / 1000.0), 0.76, damp=0.30)
        rev_r += comb_filter(tail_in, int(SAMPLE_RATE * mr / 1000.0), 0.76, damp=0.30)
    rev_l *= 0.25
    rev_r *= 0.25
    for ap_ms, g in [(5.0, 0.45), (1.7, 0.38)]:
        rev_l = allpass_filter(rev_l, int(SAMPLE_RATE * ap_ms / 1000.0), gain=g)
        rev_r = allpass_filter(rev_r, int(SAMPLE_RATE * (ap_ms + 0.4) / 1000.0), gain=g)

    wet = 0.24
    wet_sig = butter_lowpass(
        np.stack([0.45 * early_l + 0.75 * rev_l, 0.45 * early_r + 0.75 * rev_r], axis=1),
        5200.0,
        order=2,
    )
    stereo = (1.0 - wet * 0.35) * mix + wet * wet_sig

    # Fades & Normalisierung (Peak <= 0,82)
    fi = int(SAMPLE_RATE * 0.005)
    fo = int(SAMPLE_RATE * 0.45)
    win_in = 0.5 * (1.0 - np.cos(np.pi * np.arange(fi) / fi))
    win_out = 0.5 * (1.0 + np.cos(np.pi * np.arange(fo) / fo))
    stereo[:fi] *= win_in[:, None]
    stereo[n_total - fo :] *= win_out[:, None]
    stereo -= np.mean(stereo, axis=0, keepdims=True)
    rms = float(np.sqrt(np.mean(stereo ** 2)))
    if rms > 1e-8:
        stereo *= 0.155 / rms
    max_peak = 0.82
    peak = float(np.max(np.abs(stereo)))
    if peak > max_peak:
        drive = 1.35
        stereo = np.tanh(stereo * drive / max_peak) * (max_peak / np.tanh(drive))
        new_peak = float(np.max(np.abs(stereo)))
        if new_peak > max_peak:
            stereo *= max_peak / new_peak
    stereo[:fi] *= win_in[:, None]
    stereo[n_total - fo :] *= win_out[:, None]

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(stereo * 32767.0, -32767.0, 32767.0).astype("<i2")
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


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
