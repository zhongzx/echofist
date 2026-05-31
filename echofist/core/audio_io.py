"""WAV/PCM 音频读写（单声道）。"""

from __future__ import annotations

import os
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np

_PCM16_MAX: Final[int] = 32767


class AudioIOError(RuntimeError):
    pass


def float32_to_pcm16(samples: np.ndarray) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    y = np.clip(x, -1.0, 1.0)
    return (y * float(_PCM16_MAX)).astype(np.int16, copy=False)


def pcm16_to_float32(samples: np.ndarray) -> np.ndarray:
    x = np.asarray(samples, dtype=np.int16)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D int16 supported")
    return (x.astype(np.float32) / float(_PCM16_MAX)).astype(np.float32, copy=False)


def write_wav_pcm16_mono(
    path: str | Path,
    *,
    samples: np.ndarray,
    sample_rate: int,
) -> Path:
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError(f"invalid sample_rate: {sample_rate}")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    pcm = float32_to_pcm16(samples)
    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes(order="C"))

    try:
        os.chmod(p, 0o644)
    except Exception:
        pass
    return p


def read_wav_pcm16_mono(path: str | Path) -> tuple[int, np.ndarray]:
    p = Path(path)
    if not p.exists():
        raise AudioIOError(f"file not found: {p}")

    with wave.open(str(p), "rb") as wf:
        channels = int(wf.getnchannels())
        width = int(wf.getsampwidth())
        rate = int(wf.getframerate())
        n = int(wf.getnframes())
        raw = wf.readframes(n)

    if channels != 1:
        raise AudioIOError(f"only mono wav supported, got channels={channels}")
    if width != 2:
        raise AudioIOError(f"only 16-bit PCM wav supported, got sampwidth={width}")
    if rate <= 0:
        raise AudioIOError(f"invalid wav framerate: {rate}")

    pcm = np.frombuffer(raw, dtype=np.int16)
    return rate, pcm16_to_float32(pcm)


@dataclass(frozen=True)
class NormalizeStats:
    in_rms: float
    out_rms: float
    in_peak_abs_p995: float
    out_peak_abs: float
    gain_median: float


def resample_audio_mono(
    samples: np.ndarray,
    *,
    in_rate: int,
    out_rate: int,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    ir = int(in_rate)
    orate = int(out_rate)
    if ir <= 0 or orate <= 0:
        raise AudioIOError("sample rate must be positive")
    if ir == orate:
        return x
    try:
        from scipy.signal import resample_poly
    except ImportError as e:
        raise AudioIOError(
            "resampling requires scipy. Please install it with: pip install scipy"
        ) from e

    g = int(np.gcd(ir, orate))
    up = orate // g
    down = ir // g
    y = resample_poly(x, up=up, down=down).astype(np.float32, copy=False)
    return y


def normalize_audio_for_decode(
    samples: np.ndarray,
    *,
    dc_remove: bool = True,
    peak_target: float = 0.95,
    agc: bool = True,
    agc_target_rms: float = 0.10,
    agc_block_ms: float = 200.0,
    agc_alpha: float = 0.08,
    gain_min: float = 0.05,
    gain_max: float = 10.0,
    sample_rate: int,
) -> tuple[np.ndarray, NormalizeStats]:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return x, NormalizeStats(0.0, 0.0, 0.0, 0.0, 1.0)

    y = x.astype(np.float32, copy=True)
    if dc_remove:
        y = (y - float(np.mean(y))).astype(np.float32, copy=False)

    in_rms = float(np.sqrt(np.mean(y * y)))
    a = np.abs(y)
    in_peak_p995 = float(np.percentile(a, 99.5))
    peak_cap_gain = float(gain_max)
    if in_peak_p995 <= 1e-9:
        base_gain = 1.0
    else:
        peak_cap_gain = float(float(peak_target) / in_peak_p995)
        peak_cap_gain = float(np.clip(peak_cap_gain, gain_min, gain_max))
        base_gain = float(np.clip(peak_cap_gain, gain_min, gain_max))

    if not agc:
        out = np.clip(y * float(base_gain), -1.0, 1.0).astype(np.float32, copy=False)
        out_rms = float(np.sqrt(np.mean(out * out))) if out.size else 0.0
        return (
            out,
            NormalizeStats(
                in_rms=in_rms,
                out_rms=out_rms,
                in_peak_abs_p995=in_peak_p995,
                out_peak_abs=float(np.max(np.abs(out))) if out.size else 0.0,
                gain_median=float(base_gain),
            ),
        )

    block_n = int(max(1, round(float(agc_block_ms) / 1000.0 * float(sr))))
    alpha = float(np.clip(float(agc_alpha), 0.0, 1.0))
    target = float(max(1e-6, float(agc_target_rms)))
    effective_gain_max = float(min(float(gain_max), float(peak_cap_gain)))
    gain = 1.0
    gains: list[float] = []

    out = np.empty_like(y, dtype=np.float32)
    i = 0
    while i < int(y.size):
        block = y[i : i + block_n]
        if block.size == 0:
            break
        rms = float(np.sqrt(np.mean(block * block)))
        desired = float(target / max(1e-6, rms))
        desired = float(np.clip(desired, gain_min, effective_gain_max))
        gain = float((1.0 - alpha) * gain + alpha * desired)
        gain = float(np.clip(gain, gain_min, effective_gain_max))
        out[i : i + block.size] = (block * gain).astype(np.float32, copy=False)
        gains.append(gain)
        i += int(block.size)

    out = np.clip(out, -1.0, 1.0).astype(np.float32, copy=False)
    out_rms = float(np.sqrt(np.mean(out * out))) if out.size else 0.0
    gain_median = (
        float(np.median(np.asarray(gains, dtype=np.float32))) if gains else 1.0
    )
    return (
        out,
        NormalizeStats(
            in_rms=in_rms,
            out_rms=out_rms,
            in_peak_abs_p995=in_peak_p995,
            out_peak_abs=float(np.max(np.abs(out))) if out.size else 0.0,
            gain_median=gain_median,
        ),
    )


def estimate_cw_tone_hz(
    samples: np.ndarray,
    *,
    sample_rate: int,
    fmin_hz: float = 300.0,
    fmax_hz: float = 900.0,
    probe_seconds: float = 2.0,
) -> float | None:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return None

    n = int(min(int(x.size), max(1, round(float(sr) * float(probe_seconds)))))
    if n < int(0.15 * float(sr)):
        return None

    win = np.hanning(n).astype(np.float32, copy=False)
    spec = np.fft.rfft(x[:n] * win)
    mag = np.abs(spec)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))
    mask = (freqs >= float(fmin_hz)) & (freqs <= float(fmax_hz))
    if not np.any(mask):
        return None
    peak_i = int(np.argmax(mag[mask]))
    tone = float(freqs[mask][peak_i])
    if not np.isfinite(tone):
        return None
    return tone


def bandpass_filter_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    low_hz: float,
    high_hz: float,
    order: int = 4,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return x
    if float(high_hz) <= float(low_hz):
        raise AudioIOError("bandpass requires high_hz > low_hz")

    nyq = 0.5 * float(sr)
    low = float(max(1e-4, float(low_hz) / nyq))
    high = float(min(0.98, float(high_hz) / nyq))
    if high <= low:
        return x

    try:
        from scipy import signal
    except ImportError as e:
        raise AudioIOError(
            "bandpass filtering requires scipy. "
            "Please install it with: pip install scipy"
        ) from e

    b, a = signal.butter(int(order), [low, high], btype="band")
    padlen = 3 * (max(len(a), len(b)) - 1)
    if int(x.size) <= int(padlen) + 1:
        return x
    y = signal.filtfilt(b, a, x).astype(np.float32, copy=False)
    return y


def spectral_gate_denoise_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    frame_ms: float = 20.0,
    hop_ms: float = 10.0,
    noise_quantile: float = 0.20,
    reduction_db: float = 12.0,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return x

    try:
        from scipy import signal
    except ImportError as e:
        raise AudioIOError(
            "spectral denoise requires scipy. Please install it with: pip install scipy"
        ) from e

    nperseg = int(max(128, round(float(frame_ms) / 1000.0 * float(sr))))
    noverlap = int(max(0, nperseg - round(float(hop_ms) / 1000.0 * float(sr))))
    if noverlap >= nperseg:
        noverlap = nperseg - 1

    f, t, zxx = signal.stft(
        x,
        fs=float(sr),
        window="hann",
        nperseg=int(nperseg),
        noverlap=int(noverlap),
        boundary=None,
        padded=False,
    )
    if zxx.size == 0:
        return x

    mag = np.abs(zxx)
    phase = np.exp(1j * np.angle(zxx))
    nq = float(np.clip(float(noise_quantile), 0.0, 1.0))
    noise_mag = np.quantile(mag, q=nq, axis=1, keepdims=True).astype(
        np.float32, copy=False
    )

    reduction = float(10.0 ** (-float(reduction_db) / 20.0))
    target = np.maximum(mag - noise_mag, noise_mag * reduction)
    gain = target / np.maximum(mag, 1e-9)
    gain = np.clip(gain, 0.0, 1.0).astype(np.float32, copy=False)

    z_d = (gain * mag).astype(np.float32, copy=False) * phase
    _tt, y = signal.istft(
        z_d,
        fs=float(sr),
        window="hann",
        nperseg=int(nperseg),
        noverlap=int(noverlap),
        input_onesided=True,
        boundary=None,
    )
    y = y.astype(np.float32, copy=False)
    if y.size > x.size:
        y = y[: x.size]
    elif y.size < x.size:
        y = np.pad(y, (0, int(x.size) - int(y.size)))
    return np.clip(y, -1.0, 1.0).astype(np.float32, copy=False)


def envelope_gate_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    threshold_ratio: float = 0.25,
    attack_ms: float = 8.0,
    release_ms: float = 60.0,
    smooth_ms: float = 10.0,
    floor_gain: float = 0.0,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return x

    tr = float(np.clip(float(threshold_ratio), 0.0, 1.0))
    floor = float(np.clip(float(floor_gain), 0.0, 1.0))
    a_ms = float(max(0.0, float(attack_ms)))
    r_ms = float(max(0.0, float(release_ms)))
    s_ms = float(max(0.0, float(smooth_ms)))

    try:
        from scipy import signal
    except ImportError as e:
        raise AudioIOError(
            "envelope gate requires scipy. Please install it with: pip install scipy"
        ) from e

    env = np.abs(signal.hilbert(x)).astype(np.float32, copy=False)
    if s_ms > 0.0:
        win = int(max(1, round(float(s_ms) / 1000.0 * float(sr))))
        if win > 1:
            kernel = (np.ones(win, dtype=np.float32) / float(win)).astype(
                np.float32, copy=False
            )
            env = np.convolve(env, kernel, mode="same").astype(np.float32, copy=False)

    nf = float(np.percentile(env, 20.0))
    hi = float(np.percentile(env, 95.0))
    if not np.isfinite(nf) or not np.isfinite(hi):
        return x
    if hi <= nf + 1e-9:
        return x

    thr = float(nf + (hi - nf) * tr)
    m = (env >= thr).astype(np.float32, copy=False)

    if a_ms <= 0.0 and r_ms <= 0.0:
        g = m
    else:
        a_s = float(max(1e-6, float(a_ms) / 1000.0))
        r_s = float(max(1e-6, float(r_ms) / 1000.0))
        alpha_a = float(1.0 - np.exp(-1.0 / (float(sr) * a_s)))
        alpha_r = float(1.0 - np.exp(-1.0 / (float(sr) * r_s)))
        alpha_a = float(np.clip(alpha_a, 0.0, 1.0))
        alpha_r = float(np.clip(alpha_r, 0.0, 1.0))
        g = np.empty_like(m, dtype=np.float32)
        v = 0.0
        for i in range(int(m.size)):
            target = float(m[i])
            if target > v:
                v = float((1.0 - alpha_a) * v + alpha_a * target)
            else:
                v = float((1.0 - alpha_r) * v + alpha_r * target)
            g[i] = float(v)

    if floor > 0.0:
        g = (floor + (1.0 - floor) * g).astype(np.float32, copy=False)

    y = (x * g).astype(np.float32, copy=False)
    return np.clip(y, -1.0, 1.0).astype(np.float32, copy=False)


def adaptive_envelope_denoise_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    hop_ms: float = 10.0,
    smooth_ms: float = 10.0,
    noise_ms: float = 300.0,
    threshold_mul: float = 1.6,
    power: float = 2.0,
    attack_ms: float = 6.0,
    release_ms: float = 80.0,
    floor_gain: float = 0.05,
) -> np.ndarray:
    """
    自适应包络降噪：用包络的局部噪声底估计，做软门控/扩展器式的抑噪。

    相比 envelope_gate_mono 的全局阈值，这里阈值会随时间变化，
    对“前段很强、后段较弱”的录音更稳健。
    """
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise AudioIOError("only mono 1-D float32 supported")
    sr = int(sample_rate)
    if sr <= 0:
        raise AudioIOError("sample rate must be positive")
    if x.size == 0:
        return x

    hop = int(max(1, round(float(hop_ms) / 1000.0 * float(sr))))
    smooth = int(max(1, round(float(smooth_ms) / 1000.0 * float(sr))))
    noise = int(max(1, round(float(noise_ms) / 1000.0 * float(sr))))
    thr_mul = float(max(1e-6, float(threshold_mul)))
    pw = float(max(0.1, float(power)))
    floor = float(np.clip(float(floor_gain), 0.0, 1.0))
    a_ms = float(max(0.0, float(attack_ms)))
    r_ms = float(max(0.0, float(release_ms)))

    try:
        from scipy import signal
    except ImportError as e:
        raise AudioIOError(
            "adaptive envelope denoise requires scipy. "
            "Please install it with: pip install scipy"
        ) from e

    env = np.abs(signal.hilbert(x)).astype(np.float32, copy=False)
    if smooth > 1:
        kernel = (np.ones(smooth, dtype=np.float32) / float(smooth)).astype(
            np.float32, copy=False
        )
        env = np.convolve(env, kernel, mode="same").astype(np.float32, copy=False)

    n_frames = int((int(env.size) + hop - 1) // hop)
    env_frames = np.empty((n_frames,), dtype=np.float32)
    for i in range(n_frames):
        a = int(i * hop)
        b = int(min(int(env.size), a + hop))
        block = env[a:b]
        env_frames[i] = float(np.mean(block)) if block.size else 0.0

    noise_frames = int(max(1, round(float(noise) / float(hop))))
    if noise_frames % 2 == 0:
        noise_frames += 1
    if noise_frames > 1:
        floor_frames = signal.medfilt(env_frames, kernel_size=int(noise_frames)).astype(
            np.float32, copy=False
        )
    else:
        floor_frames = env_frames

    idx = (np.arange(int(env.size), dtype=np.float32) / float(hop)).astype(
        np.float32, copy=False
    )
    floor_s = np.interp(
        idx,
        np.arange(int(floor_frames.size), dtype=np.float32),
        floor_frames.astype(np.float32, copy=False),
    ).astype(np.float32, copy=False)

    thr = (floor_s * float(thr_mul)).astype(np.float32, copy=False)
    ratio = env / np.maximum(thr, 1e-9)
    g_target = np.minimum(1.0, np.power(np.maximum(ratio, 0.0), float(pw))).astype(
        np.float32, copy=False
    )

    if a_ms <= 0.0 and r_ms <= 0.0:
        g = g_target
    else:
        a_s = float(max(1e-6, float(a_ms) / 1000.0))
        r_s = float(max(1e-6, float(r_ms) / 1000.0))
        alpha_a = float(1.0 - np.exp(-1.0 / (float(sr) * a_s)))
        alpha_r = float(1.0 - np.exp(-1.0 / (float(sr) * r_s)))
        alpha_a = float(np.clip(alpha_a, 0.0, 1.0))
        alpha_r = float(np.clip(alpha_r, 0.0, 1.0))
        g = np.empty_like(g_target, dtype=np.float32)
        v = 0.0
        for i in range(int(g_target.size)):
            target = float(g_target[i])
            if target > v:
                v = float((1.0 - alpha_a) * v + alpha_a * target)
            else:
                v = float((1.0 - alpha_r) * v + alpha_r * target)
            g[i] = float(v)

    if floor > 0.0:
        g = (floor + (1.0 - floor) * g).astype(np.float32, copy=False)

    y = (x * g).astype(np.float32, copy=False)
    return np.clip(y, -1.0, 1.0).astype(np.float32, copy=False)
