from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from echofist.core.morse_decoder import MorseDecoder, MorseStreamDecoder


class AudioStreamClient(Protocol):
    async def set_frequency(self, freq: float) -> None: ...

    async def get_audio_chunk(
        self,
        *,
        timeout_seconds: float = 1.0,
    ) -> np.ndarray | None: ...

    def drain_audio_chunks(self, max_chunks: int = 8) -> list[np.ndarray]: ...


class AudioSink(Protocol):
    def feed(self, audio_data: np.ndarray) -> None: ...

    def clear(self) -> None: ...


ProgressCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class AutoTuneConfig:
    range_mhz: str
    coarse_step_hz: int = 200
    coarse_dwell_s: float = 1.8
    fine_step_hz: int = 50
    fine_span_hz: int = 600
    fine_dwell_s: float = 1.2
    min_confidence: float = 0.72
    min_hit_chars: int = 2
    post_hit_points: int = 6
    min_rms_ratio: float = 3.0
    min_rms_abs: float = 0.01
    min_rms_baseline_points: int = 6
    min_rms_samples: int = 6
    min_tone_peakiness: float = 6.0
    min_decode_peakiness: float = 4.0
    min_cw_score_ratio: float = 2.2


@dataclass(frozen=True, slots=True)
class AutoTuneStats:
    avg_rms: float
    rms_n: int
    hit_chars: int
    avg_confidence: float
    tone_peakiness: float


@dataclass(frozen=True, slots=True)
class AutoTuneResult:
    best_freq_hz: int
    coarse_best_hz: int | None
    scanned: int


def parse_mhz_range(text: str) -> tuple[float, float]:
    raw = str(text).strip()
    parts = raw.split("-", 1)
    if len(parts) != 2:
        raise ValueError(f"无效的频率范围: {raw}")
    a = float(parts[0].strip())
    b = float(parts[1].strip())
    lo = min(a, b)
    hi = max(a, b)
    if hi - lo < 0.000_001:
        raise ValueError(f"频率范围过窄: {lo}-{hi}")
    return lo, hi


def build_grid_frequencies_hz(
    lo_mhz: float,
    hi_mhz: float,
    *,
    step_hz: int,
    n_max: int = 600,
) -> list[int]:
    step = int(step_hz)
    if step <= 0:
        raise ValueError(f"无效的 step_hz: {step_hz}")
    lo_hz = int(round(float(lo_mhz) * 1_000_000.0))
    hi_hz = int(round(float(hi_mhz) * 1_000_000.0))
    if hi_hz < lo_hz:
        lo_hz, hi_hz = hi_hz, lo_hz
    out: list[int] = []
    f_hz = int(lo_hz)
    while f_hz <= int(hi_hz) and len(out) < int(n_max):
        out.append(int(f_hz))
        f_hz += int(step)
    return out


def rank_by_stats(per_freq: dict[int, AutoTuneStats]) -> list[int]:
    return [
        int(k)
        for k, _v in sorted(
            per_freq.items(),
            key=lambda kv: (
                -int(kv[1].hit_chars),
                -float(kv[1].avg_confidence),
                -float(kv[1].avg_rms),
                float(kv[0]),
            ),
        )
    ]


async def auto_tune_frequency(
    client: AudioStreamClient,
    *,
    config: AutoTuneConfig,
    decoder: MorseDecoder | None = None,
    audio_sink: AudioSink | None = None,
    on_progress: ProgressCallback | None = None,
) -> AutoTuneResult:
    lo_mhz, hi_mhz = parse_mhz_range(config.range_mhz)
    grid_hz = build_grid_frequencies_hz(lo_mhz, hi_mhz, step_hz=config.coarse_step_hz)
    if not grid_hz:
        raise ValueError("扫描范围没有产生任何频点")

    base_decoder = decoder or MorseDecoder()
    if on_progress is not None:
        on_progress(
            f"自动收台：粗扫 {config.range_mhz} (step={config.coarse_step_hz}Hz)"
        )
    coarse = await _scan_grid(
        client,
        freqs_hz=grid_hz,
        dwell_s=float(config.coarse_dwell_s),
        decoder=base_decoder,
        min_confidence=float(config.min_confidence),
        min_hit_chars=int(config.min_hit_chars),
        post_hit_points=int(config.post_hit_points),
        min_rms_ratio=float(config.min_rms_ratio),
        min_rms_abs=float(config.min_rms_abs),
        min_rms_baseline_points=int(config.min_rms_baseline_points),
        min_rms_samples=int(config.min_rms_samples),
        min_tone_peakiness=float(config.min_tone_peakiness),
        min_decode_peakiness=float(config.min_decode_peakiness),
        min_cw_score_ratio=float(config.min_cw_score_ratio),
        audio_sink=audio_sink,
        on_progress=on_progress,
        stage="粗扫",
    )
    coarse_best_hz = coarse.best_freq_hz

    fine_center = int(coarse_best_hz)
    half = int(max(0, int(config.fine_span_hz))) // 2
    fine_lo_hz = int(fine_center - half)
    fine_hi_hz = int(fine_center + half)
    fine_grid_hz = build_grid_frequencies_hz(
        float(fine_lo_hz) / 1_000_000.0,
        float(fine_hi_hz) / 1_000_000.0,
        step_hz=int(config.fine_step_hz),
        n_max=600,
    )
    if not fine_grid_hz:
        return AutoTuneResult(
            best_freq_hz=int(coarse_best_hz),
            coarse_best_hz=int(coarse_best_hz),
            scanned=int(coarse.scanned),
        )

    if on_progress is not None:
        on_progress(
            "自动收台：细扫 "
            f"{float(fine_lo_hz) / 1_000_000.0:.6f}-"
            f"{float(fine_hi_hz) / 1_000_000.0:.6f} "
            f"(step={config.fine_step_hz}Hz)"
        )
    fine = await _scan_grid(
        client,
        freqs_hz=fine_grid_hz,
        dwell_s=float(config.fine_dwell_s),
        decoder=base_decoder,
        min_confidence=float(config.min_confidence),
        min_hit_chars=int(config.min_hit_chars),
        post_hit_points=int(config.post_hit_points),
        min_rms_ratio=float(config.min_rms_ratio),
        min_rms_abs=float(config.min_rms_abs),
        min_rms_baseline_points=int(config.min_rms_baseline_points),
        min_rms_samples=int(config.min_rms_samples),
        min_tone_peakiness=float(config.min_tone_peakiness),
        min_decode_peakiness=float(config.min_decode_peakiness),
        min_cw_score_ratio=float(config.min_cw_score_ratio),
        audio_sink=audio_sink,
        on_progress=on_progress,
        stage="细扫",
    )
    return AutoTuneResult(
        best_freq_hz=int(fine.best_freq_hz),
        coarse_best_hz=int(coarse_best_hz),
        scanned=int(coarse.scanned + fine.scanned),
    )


@dataclass(frozen=True, slots=True)
class _ScanGridResult:
    best_freq_hz: int
    scanned: int


async def _scan_grid(
    client: AudioStreamClient,
    *,
    freqs_hz: list[int],
    dwell_s: float,
    decoder: MorseDecoder,
    min_confidence: float,
    min_hit_chars: int,
    post_hit_points: int,
    min_rms_ratio: float,
    min_rms_abs: float,
    min_rms_baseline_points: int,
    min_rms_samples: int,
    min_tone_peakiness: float,
    min_decode_peakiness: float,
    min_cw_score_ratio: float,
    audio_sink: AudioSink | None,
    on_progress: ProgressCallback | None,
    stage: str,
) -> _ScanGridResult:
    per_freq: dict[int, AutoTuneStats] = {}
    scanned = 0
    baseline_rms: list[float] = []
    baseline_cw: list[float] = []
    stop_after: int | None = None

    stream = MorseStreamDecoder(
        decoder=decoder,
        analysis_window_s=1.0,
        stable_delay_s=0.12,
        max_buffer_s=3.0,
    )

    total = int(len(freqs_hz))
    for f_hz in freqs_hz:
        scanned += 1
        if on_progress is not None:
            on_progress(
                f"自动收台：{stage} {scanned}/{total} "
                f"freq={float(int(f_hz)) / 1_000_000.0:.6f}"
            )
        await client.set_frequency(float(int(f_hz)) / 1_000_000.0)
        stream.reset()
        _ = client.drain_audio_chunks(max_chunks=16)
        if audio_sink is not None:
            audio_sink.clear()
        await asyncio.sleep(0.25)

        stats = await _probe_current_frequency(
            client,
            stream=stream,
            dwell_s=float(dwell_s),
            min_confidence=float(min_confidence),
            audio_sink=audio_sink,
            tick_sample_rate_hz=int(decoder.sample_rate),
        )
        per_freq[int(f_hz)] = stats
        if int(stats.rms_n) >= int(min_rms_samples) and float(stats.avg_rms) > 0.0:
            baseline_rms.append(float(stats.avg_rms))
            baseline_rms = baseline_rms[-24:]

        baseline_ready = int(len(baseline_rms)) >= int(min_rms_baseline_points)
        noise_ref = (
            float(np.median(baseline_rms)) if baseline_ready else float(stats.avg_rms)
        )
        ratio = float(stats.avg_rms) / max(1e-6, float(noise_ref))
        cw_score = float(stats.avg_rms) * max(0.0, float(stats.tone_peakiness) - 1.0)
        if int(stats.rms_n) >= int(min_rms_samples) and cw_score > 0.0:
            baseline_cw.append(float(cw_score))
            baseline_cw = baseline_cw[-24:]
        cw_ready = int(len(baseline_cw)) >= int(min_rms_baseline_points)
        cw_ref = float(np.median(baseline_cw)) if cw_ready else float(cw_score)
        cw_ratio = float(cw_score) / max(1e-6, float(cw_ref))

        cw_hit = (
            cw_ready
            and int(stats.rms_n) >= int(min_rms_samples)
            and float(stats.avg_rms) >= float(min_rms_abs)
            and float(stats.tone_peakiness) >= float(min_tone_peakiness)
            and cw_ratio >= float(min_cw_score_ratio)
        )
        early_cw_hit = (
            (not cw_ready)
            and int(stats.rms_n) >= int(min_rms_samples)
            and float(stats.avg_rms) >= float(min_rms_abs)
            and float(stats.tone_peakiness) >= float(min_tone_peakiness) * 1.8
        )
        decode_hit = (
            int(stats.hit_chars) >= int(min_hit_chars)
            and float(stats.avg_confidence) >= float(min_confidence)
            and float(stats.tone_peakiness) >= float(min_decode_peakiness)
        )
        is_hit = bool(cw_hit or early_cw_hit or decode_hit)

        if on_progress is not None:
            on_progress(
                f"自动收台：{stage} {scanned}/{total} "
                f"freq={float(int(f_hz)) / 1_000_000.0:.6f} "
                f"hits={int(stats.hit_chars)} conf={float(stats.avg_confidence):.2f} "
                f"rms={float(stats.avg_rms):.4f} x{ratio:.1f} "
                f"tone={float(stats.tone_peakiness):.1f} cw={cw_ratio:.1f}"
            )

        if is_hit and stop_after is None:
            stop_after = int(scanned + max(0, int(post_hit_points)))
        if stop_after is not None and int(scanned) >= int(stop_after):
            break

    ranked = rank_by_stats(per_freq)
    best = int(ranked[0]) if ranked else int(freqs_hz[0])
    return _ScanGridResult(best_freq_hz=best, scanned=int(scanned))


async def _probe_current_frequency(
    client: AudioStreamClient,
    *,
    stream: MorseStreamDecoder,
    dwell_s: float,
    min_confidence: float,
    audio_sink: AudioSink | None,
    tick_sample_rate_hz: int,
) -> AutoTuneStats:
    deadline = time.monotonic() + float(dwell_s)
    rms_sum = 0.0
    rms_n = 0
    tone_sum = 0.0
    tone_n = 0
    total_chars = 0
    conf_weighted_sum = 0.0
    tick_sent = False
    last_audio_at = time.monotonic()

    while time.monotonic() < deadline:
        chunk = await client.get_audio_chunk(timeout_seconds=0.5)
        if chunk is None:
            if audio_sink is not None and not tick_sent:
                if (time.monotonic() - last_audio_at) >= 0.6:
                    audio_sink.feed(_make_tick(int(tick_sample_rate_hz)))
                    tick_sent = True
            await asyncio.sleep(0)
            continue
        last_audio_at = time.monotonic()
        drained = client.drain_audio_chunks(max_chunks=8)
        blocks = [chunk, *drained] if drained else [chunk]
        for block in blocks:
            if audio_sink is not None:
                audio_sink.feed(block)
            if block.size:
                rms_sum += float(np.sqrt(np.mean(block * block)))
                rms_n += 1
                peakiness = _tone_peakiness(
                    block,
                    sample_rate_hz=int(tick_sample_rate_hz),
                )
                if peakiness is not None:
                    tone_sum += float(peakiness)
                    tone_n += 1
            result = stream.feed(block)
            if not result.text:
                continue
            text = str(result.text).strip()
            if not text:
                continue
            chars = int(len(text.replace(" ", "")))
            if chars <= 0:
                continue
            total_chars += int(chars)
            conf_weighted_sum += float(result.confidence) * float(chars)
        await asyncio.sleep(0)

    avg_rms = (float(rms_sum) / float(rms_n)) if rms_n else 0.0
    denom = float(max(1, total_chars))
    avg_conf = float(conf_weighted_sum) / denom if total_chars else 0.0
    avg_tone = (float(tone_sum) / float(tone_n)) if tone_n else 0.0
    return AutoTuneStats(
        avg_rms=float(avg_rms),
        rms_n=int(rms_n),
        hit_chars=int(total_chars),
        avg_confidence=float(avg_conf),
        tone_peakiness=float(avg_tone),
    )


def _make_tick(sample_rate_hz: int) -> np.ndarray:
    sr = int(sample_rate_hz)
    if sr <= 0:
        sr = 12000
    n = max(1, int(round(0.03 * float(sr))))
    t = np.arange(n, dtype=np.float32) / float(sr)
    tone = np.sin(2.0 * np.pi * 650.0 * t).astype(np.float32, copy=False)
    fade_n = max(1, int(round(0.004 * float(sr))))
    fade = np.ones(n, dtype=np.float32)
    fade[:fade_n] = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
    fade[-fade_n:] = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
    return (tone * fade * np.float32(0.12)).astype(np.float32, copy=False)


def _tone_peakiness(audio_data: np.ndarray, *, sample_rate_hz: int) -> float | None:
    if audio_data.size < 512:
        return None
    sr = int(sample_rate_hz)
    if sr <= 0:
        return None
    n = int(min(int(audio_data.size), 4096))
    x = audio_data[-n:].astype(np.float32, copy=False)
    window = np.hanning(n).astype(np.float32, copy=False)
    spec = np.fft.rfft(x * window)
    mag = np.abs(spec)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))
    band = (freqs >= 300.0) & (freqs <= 900.0)
    if not np.any(band):
        return None
    band_mag = mag[band]
    mean = float(np.mean(band_mag))
    if mean <= 0.0:
        return None
    peak = float(np.max(band_mag))
    return float(peak / mean)
