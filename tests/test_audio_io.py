from __future__ import annotations

from pathlib import Path

import numpy as np

from echofist.core.audio_io import (
    adaptive_envelope_denoise_mono,
    bandpass_filter_mono,
    envelope_gate_mono,
    estimate_cw_tone_hz,
    float32_to_pcm16,
    normalize_audio_for_decode,
    pcm16_to_float32,
    read_wav_pcm16_mono,
    resample_audio_mono,
    spectral_gate_denoise_mono,
    write_wav_pcm16_mono,
)


def test_float32_pcm16_roundtrip() -> None:
    x = np.array([-1.2, -1.0, -0.5, 0.0, 0.5, 1.0, 1.2], dtype=np.float32)
    pcm = float32_to_pcm16(x)
    y = pcm16_to_float32(pcm)
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert float(np.min(y)) >= -1.0
    assert float(np.max(y)) <= 1.0


def test_wav_write_read(tmp_path: Path) -> None:
    sr = 12000
    t = np.arange(sr, dtype=np.float32) / float(sr)
    x = (0.2 * np.sin(2.0 * np.pi * 600.0 * t)).astype(np.float32, copy=False)
    path = tmp_path / "test.wav"

    out = write_wav_pcm16_mono(path, samples=x, sample_rate=sr)
    rr, y = read_wav_pcm16_mono(out)

    assert rr == sr
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert float(np.max(np.abs(y))) > 0.05


def test_resample_audio_mono_changes_length() -> None:
    sr = 12000
    t = np.arange(sr, dtype=np.float32) / float(sr)
    x = (0.2 * np.sin(2.0 * np.pi * 600.0 * t)).astype(np.float32, copy=False)

    y = resample_audio_mono(x, in_rate=sr, out_rate=8000)
    assert y.dtype == np.float32
    assert abs(int(y.size) - 8000) <= 2


def test_normalize_audio_for_decode_removes_dc_and_limits_peak() -> None:
    sr = 12000
    t = np.arange(sr, dtype=np.float32) / float(sr)
    x = (0.15 * np.sin(2.0 * np.pi * 600.0 * t) + 0.2).astype(np.float32, copy=False)

    y, stats = normalize_audio_for_decode(
        x,
        dc_remove=True,
        peak_target=0.95,
        agc=False,
        sample_rate=sr,
    )
    assert y.dtype == np.float32
    assert abs(float(np.mean(y))) < 1e-3
    assert float(np.max(np.abs(y))) <= 1.0
    assert float(stats.in_rms) > 0.0
    assert float(stats.out_rms) > 0.0


def test_normalize_audio_for_decode_agc_targets_rms() -> None:
    sr = 12000
    n = sr * 3
    t = np.arange(n, dtype=np.float32) / float(sr)
    env = np.linspace(0.05, 0.25, n, dtype=np.float32)
    x = (env * np.sin(2.0 * np.pi * 600.0 * t)).astype(np.float32, copy=False)

    y, stats = normalize_audio_for_decode(
        x,
        dc_remove=False,
        peak_target=0.95,
        agc=True,
        agc_target_rms=0.10,
        agc_block_ms=200.0,
        agc_alpha=0.12,
        sample_rate=sr,
    )
    assert y.dtype == np.float32
    assert float(np.max(np.abs(y))) <= 1.0
    assert 0.06 <= float(stats.out_rms) <= 0.14


def test_estimate_cw_tone_hz_finds_tone() -> None:
    sr = 12000
    n = sr * 2
    t = np.arange(n, dtype=np.float32) / float(sr)
    x = (0.12 * np.sin(2.0 * np.pi * 650.0 * t)).astype(np.float32, copy=False)
    tone = estimate_cw_tone_hz(x, sample_rate=sr, probe_seconds=1.5)
    assert tone is not None
    assert 600.0 <= float(tone) <= 700.0


def test_bandpass_filter_mono_runs() -> None:
    sr = 12000
    n = sr * 2
    t = np.arange(n, dtype=np.float32) / float(sr)
    x = (
        0.12 * np.sin(2.0 * np.pi * 650.0 * t) + 0.02 * np.sin(2.0 * np.pi * 1200.0 * t)
    ).astype(np.float32, copy=False)
    y = bandpass_filter_mono(x, sample_rate=sr, low_hz=550.0, high_hz=750.0)
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert float(np.max(np.abs(y))) > 0.01


def test_spectral_gate_denoise_mono_runs() -> None:
    sr = 12000
    n = sr * 2
    t = np.arange(n, dtype=np.float32) / float(sr)
    rng = np.random.default_rng(0)
    x = (
        0.08 * np.sin(2.0 * np.pi * 650.0 * t)
        + 0.05 * rng.standard_normal(n).astype(np.float32)
    ).astype(np.float32, copy=False)
    y = spectral_gate_denoise_mono(x, sample_rate=sr, reduction_db=10.0)
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert np.all(np.isfinite(y))


def test_envelope_gate_mono_runs() -> None:
    sr = 12000
    n = sr * 2
    t = np.arange(n, dtype=np.float32) / float(sr)
    rng = np.random.default_rng(0)
    carrier = 0.10 * np.sin(2.0 * np.pi * 650.0 * t)
    gate = np.zeros(n, dtype=np.float32)
    gate[int(0.3 * sr) : int(0.8 * sr)] = 1.0
    x = (carrier * gate + 0.03 * rng.standard_normal(n).astype(np.float32)).astype(
        np.float32,
        copy=False,
    )
    y = envelope_gate_mono(
        x,
        sample_rate=sr,
        threshold_ratio=0.25,
        attack_ms=6.0,
        release_ms=50.0,
        smooth_ms=10.0,
        floor_gain=0.0,
    )
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert np.all(np.isfinite(y))


def test_adaptive_envelope_denoise_mono_runs() -> None:
    sr = 12000
    n = sr * 3
    t = np.arange(n, dtype=np.float32) / float(sr)
    rng = np.random.default_rng(0)
    carrier = 0.10 * np.sin(2.0 * np.pi * 650.0 * t)
    gate = np.zeros(n, dtype=np.float32)
    gate[int(0.3 * sr) : int(1.2 * sr)] = 1.0
    gate[int(1.7 * sr) : int(2.4 * sr)] = 1.0
    x = (carrier * gate + 0.03 * rng.standard_normal(n).astype(np.float32)).astype(
        np.float32,
        copy=False,
    )
    y = adaptive_envelope_denoise_mono(
        x,
        sample_rate=sr,
        noise_ms=300.0,
        threshold_mul=1.6,
        power=2.0,
        floor_gain=0.05,
    )
    assert y.dtype == np.float32
    assert y.shape == x.shape
    assert np.all(np.isfinite(y))
