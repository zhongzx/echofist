"""
摩尔斯解码器模块
"""

import re
from dataclasses import dataclass

import numpy as np
from scipy import signal

from echofist.config import load_config
from echofist.logger import get_logger


@dataclass(frozen=True, slots=True)
class GgLikeDecodeResult:
    text: str
    confidence: float
    pitch_hz: float
    speed_wpm: float
    cost: float


def _resample_mono(
    samples: np.ndarray,
    *,
    sample_rate_in: int,
    sample_rate_out: int,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise ValueError("only mono 1-D arrays supported")
    sr_in = int(sample_rate_in)
    sr_out = int(sample_rate_out)
    if sr_in <= 0 or sr_out <= 0:
        raise ValueError("sample rates must be positive")
    if x.size == 0 or sr_in == sr_out:
        return x.astype(np.float32, copy=False)
    g = int(np.gcd(sr_in, sr_out))
    up = int(sr_out // g)
    down = int(sr_in // g)
    y = signal.resample_poly(x, up, down).astype(np.float32, copy=False)
    return y


def _stfft_estimate_pitch_hz(
    samples: np.ndarray,
    *,
    sample_rate: int,
    f_min_hz: float,
    f_max_hz: float,
    history_s: float = 3.0,
    fft_size: int = 512,
    fft_step: int = 128,
) -> float:
    sr = int(sample_rate)
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return 0.0
    n_hist = int(min(int(x.size), round(float(history_s) * float(sr))))
    if n_hist <= int(fft_size):
        return 0.0
    x = x[:n_hist]

    n = int(fft_size)
    step = int(max(1, int(fft_step)))
    win = np.hamming(n).astype(np.float32, copy=False)
    f = np.fft.rfftfreq(n, d=1.0 / float(sr))
    mask = (f >= float(f_min_hz)) & (f <= float(f_max_hz))
    if not np.any(mask):
        return 0.0

    acc = np.zeros_like(f, dtype=np.float64)
    for i in range(0, int(x.size) - n + 1, step):
        frame = x[i : i + n]
        spec = np.fft.rfft(frame * win)
        acc += (np.abs(spec) ** 2).astype(np.float64, copy=False)
    if float(np.max(acc[mask])) <= 0.0:
        return 0.0
    idx = int(np.argmax(acc[mask]))
    pitch = float(f[mask][idx])
    return pitch


def _goertzel_power(
    frame: np.ndarray,
    *,
    sample_rate: int,
    frequency_hz: float,
    window: np.ndarray,
) -> float:
    x = np.asarray(frame, dtype=np.float32)
    if x.size == 0:
        return 0.0
    sr = float(sample_rate)
    w = 2.0 * float(np.pi) * float(frequency_hz) / sr
    wr = float(np.cos(w))
    wi = float(np.sin(w))
    coeff = 2.0 * wr
    sprev = 0.0
    sprev2 = 0.0
    for i in range(int(x.size)):
        s = float(window[i]) * float(x[i]) + coeff * sprev - sprev2
        sprev2 = sprev
        sprev = s
    real = sprev * wr - sprev2
    imag = -sprev * wi
    return float(real * real + imag * imag)


def _goertzel_power_series(
    samples: np.ndarray,
    *,
    sample_rate: int,
    frequency_hz: float,
    window_n: int = 64,
    hop_n: int = 16,
) -> tuple[np.ndarray, float]:
    x = np.asarray(samples, dtype=np.float32)
    if x.size < int(window_n):
        return np.zeros((0,), dtype=np.float32), float(hop_n) / float(sample_rate)
    n = int(window_n)
    hop = int(max(1, int(hop_n)))
    win = np.hamming(n).astype(np.float32, copy=False)
    n_frames = int(1 + (int(x.size) - n) // hop)
    out = np.empty((n_frames,), dtype=np.float32)
    for i in range(n_frames):
        a = int(i * hop)
        frame = x[a : a + n]
        out[i] = float(
            _goertzel_power(
                frame,
                sample_rate=int(sample_rate),
                frequency_hz=float(frequency_hz),
                window=win,
            )
        )
    hop_s = float(hop) / float(sample_rate)
    return out, hop_s


def _hysteresis_mask(
    ratio: np.ndarray,
    *,
    on_threshold: float,
    off_threshold: float,
) -> np.ndarray:
    r = np.asarray(ratio, dtype=np.float32)
    out = np.zeros((int(r.size),), dtype=np.bool_)
    state = False
    th_on = float(on_threshold)
    th_off = float(off_threshold)
    for i in range(int(r.size)):
        v = float(r[i])
        if not state:
            if v >= th_on:
                state = True
        else:
            if v <= th_off:
                state = False
        out[i] = bool(state)
    return out


def _runs_from_mask(mask: np.ndarray) -> list[tuple[bool, int]]:
    m = np.asarray(mask, dtype=np.bool_)
    if m.size == 0:
        return []
    runs: list[tuple[bool, int]] = []
    cur = bool(m[0])
    n = 1
    for i in range(1, int(m.size)):
        v = bool(m[i])
        if v == cur:
            n += 1
        else:
            runs.append((cur, int(n)))
            cur = v
            n = 1
    runs.append((cur, int(n)))
    return runs


def _adaptive_noise_floor(
    power: np.ndarray,
    *,
    hop_s: float,
    rise_time_s: float,
    fall_time_s: float,
) -> np.ndarray:
    p = np.asarray(power, dtype=np.float32)
    if p.size == 0:
        return p
    dt = float(hop_s)
    tau_up = float(max(1e-3, float(rise_time_s)))
    tau_dn = float(max(1e-3, float(fall_time_s)))
    a_up = float(np.exp(-dt / tau_up))
    a_dn = float(np.exp(-dt / tau_dn))
    out = np.empty((int(p.size),), dtype=np.float32)
    floor = float(p[0])
    out[0] = float(floor)
    for i in range(1, int(p.size)):
        v = float(p[i])
        if v > floor:
            floor = a_up * floor + (1.0 - a_up) * v
        else:
            floor = a_dn * floor + (1.0 - a_dn) * v
        out[i] = float(floor)
    return out


def _bandpass_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    low_hz: float,
    high_hz: float,
    order: int = 4,
) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return x
    sr = float(sample_rate)
    lo = float(low_hz)
    hi = float(high_hz)
    nyq = 0.5 * sr
    lo = float(np.clip(lo, 5.0, nyq - 5.0))
    hi = float(np.clip(hi, lo + 5.0, nyq - 5.0))
    if not (lo < hi):
        return x
    b, a = signal.butter(int(order), [lo / nyq, hi / nyq], btype="bandpass")
    y = signal.filtfilt(b, a, x).astype(np.float32, copy=False)
    return y


def _clean_runs(
    runs: list[tuple[bool, int]],
    *,
    min_on_hops: int,
    min_off_hops: int,
) -> list[tuple[bool, int]]:
    if not runs:
        return []
    out: list[tuple[bool, int]] = []
    for value, n in runs:
        v = bool(value)
        k = int(n)
        if v and k < int(min_on_hops):
            v = False
        if (not v) and k < int(min_off_hops):
            v = True
        if not out:
            out.append((v, k))
            continue
        pv, pn = out[-1]
        if pv == v:
            out[-1] = (pv, int(pn + k))
        else:
            out.append((v, k))
    while out and out[0][1] <= 0:
        out.pop(0)
    while out and out[-1][1] <= 0:
        out.pop()
    return out


def _ema_smooth(
    x: np.ndarray,
    *,
    hop_s: float,
    tau_s: float,
) -> np.ndarray:
    a = float(np.exp(-float(hop_s) / float(max(1e-6, float(tau_s)))))
    v = np.asarray(x, dtype=np.float32)
    if v.size == 0:
        return v
    out = np.empty((int(v.size),), dtype=np.float32)
    y = float(v[0])
    out[0] = float(y)
    for i in range(1, int(v.size)):
        y = a * y + (1.0 - a) * float(v[i])
        out[i] = float(y)
    return out


def _activity_slices(
    log_ratio: np.ndarray,
    *,
    hop_s: float,
    low_threshold: float,
    margin_s: float,
    merge_gap_s: float,
    min_len_s: float,
    keep_top_k: int,
) -> list[slice]:
    r = np.asarray(log_ratio, dtype=np.float32)
    if r.size == 0:
        return []

    active = r > float(low_threshold)
    if not bool(np.any(active)):
        return [slice(0, int(r.size))]

    raw: list[tuple[int, int]] = []
    i = 0
    n = int(r.size)
    while i < n:
        if not bool(active[i]):
            i += 1
            continue
        j = i + 1
        while j < n and bool(active[j]):
            j += 1
        raw.append((int(i), int(j)))
        i = j

    if not raw:
        return [slice(0, int(r.size))]

    merge_gap = int(max(0, round(float(merge_gap_s) / float(hop_s))))
    merged: list[tuple[int, int]] = []
    for a, b in raw:
        if not merged:
            merged.append((int(a), int(b)))
            continue
        pa, pb = merged[-1]
        if int(a) - int(pb) <= int(merge_gap):
            merged[-1] = (int(pa), int(max(pb, b)))
        else:
            merged.append((int(a), int(b)))

    margin = int(max(0, round(float(margin_s) / float(hop_s))))
    min_len = int(max(1, round(float(min_len_s) / float(hop_s))))

    scored: list[tuple[float, int, int]] = []
    for a, b in merged:
        aa = max(0, int(a - margin))
        bb = min(int(r.size), int(b + margin))
        if (bb - aa) < int(min_len):
            continue
        score = float(np.sum(np.maximum(r[aa:bb] - float(low_threshold), 0.0)))
        scored.append((float(score), int(aa), int(bb)))

    if not scored:
        return [slice(0, int(r.size))]

    best_score = float(max(s[0] for s in scored))
    if best_score <= 0.0:
        return [slice(0, int(r.size))]

    rel_keep = 0.20
    cand = [s for s in scored if float(s[0]) >= float(best_score) * float(rel_keep)]
    cand.sort(key=lambda t: t[0], reverse=True)
    top = cand[: int(max(1, keep_top_k))]
    top.sort(key=lambda t: t[1])
    return [slice(int(a), int(b)) for _score, a, b in top]


def _ei_ratio_penalty(text: str) -> float:
    s = "".join(ch for ch in str(text).upper() if ch.isalnum())
    if len(s) < 10:
        return 0.0
    ei = int(s.count("E") + s.count("I"))
    ratio = float(ei) / float(len(s))
    if ratio >= 0.65:
        return 0.35
    if ratio >= 0.55:
        return 0.20
    if ratio >= 0.45:
        return 0.10
    return 0.0


def _best_target(u: float, targets: tuple[float, ...]) -> tuple[float, float]:
    best = float(targets[0])
    best_rel = abs(float(u) - best) / float(best)
    second_rel = float("inf")
    for t in targets[1:]:
        tt = float(t)
        rel = abs(float(u) - tt) / float(tt)
        if rel < best_rel:
            second_rel = best_rel
            best_rel = rel
            best = tt
        elif rel < second_rel:
            second_rel = rel
    gap = float(max(0.0, second_rel - best_rel))
    return float(best), float(gap)


def _shape_cost(
    u: float,
    *,
    ideal: float,
    tol: float,
    hard_min: float,
    hard_max: float,
    ambiguity_gap: float,
) -> float:
    uu = float(u)
    if uu < float(hard_min) or uu > float(hard_max):
        return 1.0
    rel = abs(uu - float(ideal)) / float(max(1e-6, float(ideal)))
    base = float(np.clip((rel / float(max(1e-6, float(tol)))) ** 2, 0.0, 1.0))
    amb = 0.0
    if float(ambiguity_gap) < 0.18:
        amb = float(np.clip((0.18 - float(ambiguity_gap)) / 0.18, 0.0, 1.0)) * 0.25
    return float(np.clip(base + amb, 0.0, 1.0))


def _decode_runs_build_pieces(
    runs: list[tuple[bool, int]],
    *,
    dit_hops: float,
) -> tuple[list[str], list[float], list[int], int]:
    pieces: list[str] = []
    piece_costs: list[float] = []
    piece_alnum: list[int] = []
    cur_sym: list[str] = []
    cur_costs: list[float] = []
    unknown_count = 0

    idx = 0
    while idx < len(runs) and not runs[idx][0]:
        idx += 1

    def flush_char(extra_cost: float) -> None:
        nonlocal unknown_count
        code = "".join(cur_sym)
        cur_sym.clear()
        if not code:
            cur_costs.clear()
            return
        ch = MorseDecoder.REVERSE_MORSE.get(code, "?")
        is_unknown = ch == "?"
        if is_unknown:
            unknown_count += 1
        if cur_costs:
            base = float(np.mean(np.asarray(cur_costs, dtype=np.float32)))
        else:
            base = 1.0
        cur_costs.clear()
        unk = 0.40 if is_unknown else 0.0
        total = float(np.clip(base + float(extra_cost) + unk, 0.0, 1.0))
        pieces.append(str(ch))
        piece_costs.append(float(total))
        piece_alnum.append(1 if str(ch).isalnum() else 0)

    for is_on, n_hops in runs[idx:]:
        u = float(n_hops) / float(dit_hops)
        if is_on:
            ideal, gap = _best_target(u, (1.0, 3.0))
            cur_sym.append("." if ideal < 2.0 else "-")
            cur_costs.append(
                _shape_cost(
                    u,
                    ideal=float(ideal),
                    tol=0.33,
                    hard_min=0.45,
                    hard_max=4.8,
                    ambiguity_gap=float(gap),
                )
            )
            continue
        ideal, gap = _best_target(u, (1.0, 3.0, 7.0))
        gap_cost = _shape_cost(
            u,
            ideal=float(ideal),
            tol=0.45,
            hard_min=0.35,
            hard_max=10.5,
            ambiguity_gap=float(gap),
        )
        if ideal <= 1.5:
            cur_costs.append(float(gap_cost) * 0.30)
            continue
        flush_char(float(gap_cost) * 0.35)
        if ideal >= 5.0 and pieces and pieces[-1] != " ":
            pieces.append(" ")
            piece_costs.append(float(gap_cost) * 0.25)
            piece_alnum.append(0)

    if cur_sym:
        flush_char(0.0)
    return pieces, piece_costs, piece_alnum, int(unknown_count)


def _best_prefix_by_avg_cost(
    *,
    piece_costs: list[float],
    piece_alnum: list[int],
    min_keep_alnum: int,
) -> int:
    if not piece_costs:
        return 0
    cum_cost = np.cumsum(np.asarray(piece_costs, dtype=np.float32))
    cum_alnum = np.cumsum(np.asarray(piece_alnum, dtype=np.int32))
    best_i = int(len(piece_costs))
    best_avg = float(cum_cost[-1] / float(max(1, best_i)))
    for i in range(1, int(len(piece_costs)) + 1):
        if int(cum_alnum[i - 1]) < int(min_keep_alnum):
            continue
        avg = float(cum_cost[i - 1] / float(i))
        if avg <= float(best_avg) - 1e-9:
            best_avg = float(avg)
            best_i = int(i)
    return int(best_i)


def _gglike_decode_segments_for_params(
    log_ratio: np.ndarray,
    segments: list[slice],
    *,
    hop_s: float,
    on_threshold: float,
    off_threshold: float,
    wpm: float,
) -> tuple[str, float, int, float]:
    if not segments:
        return "", 1.0, 0, 0.0
    dit_s = 1.2 / float(max(1.0, float(wpm)))
    dit_hops = float(dit_s) / float(hop_s)
    min_on_hops = int(max(1, round(0.55 * dit_hops)))
    min_off_hops = int(max(1, round(0.25 * dit_hops)))

    seg_texts: list[str] = []
    seg_costs: list[float] = []
    seg_weights: list[int] = []
    total_alnum = 0
    for seg in segments:
        seg_ratio = np.asarray(log_ratio[seg], dtype=np.float32)
        if seg_ratio.size == 0:
            continue
        mask = _hysteresis_mask(
            seg_ratio,
            on_threshold=float(on_threshold),
            off_threshold=float(off_threshold),
        )
        raw_runs = _runs_from_mask(mask)
        runs = _clean_runs(
            raw_runs,
            min_on_hops=int(min_on_hops),
            min_off_hops=int(min_off_hops),
        )
        text, cost, n_alnum = _decode_runs_cost(
            runs,
            hop_s=float(hop_s),
            speed_wpm=float(wpm),
        )
        if n_alnum <= 0:
            continue
        cleaned = str(text).strip()
        if not cleaned:
            continue
        seg_texts.append(cleaned)
        seg_costs.append(float(cost))
        seg_weights.append(int(max(1, n_alnum)))
        total_alnum += int(n_alnum)

    if not seg_texts or total_alnum <= 0:
        return "", 1.0, 0, 0.0

    merged_text = " ".join(seg_texts).replace("  ", " ").strip()
    if not merged_text:
        return "", 1.0, 0, 0.0

    weight_sum = float(sum(seg_weights))
    weighted_cost = float(
        sum(float(c) * float(w) for c, w in zip(seg_costs, seg_weights, strict=False))
        / float(max(1e-9, weight_sum))
    )
    text_score = float(_score_decoded_text(merged_text))
    return str(merged_text), float(weighted_cost), int(total_alnum), float(text_score)


def _decode_runs_cost(
    runs: list[tuple[bool, int]],
    *,
    hop_s: float,
    speed_wpm: float,
) -> tuple[str, float, int]:
    if not runs:
        return "", 1.0, 0
    wpm = float(speed_wpm)
    if wpm <= 0.0:
        return "", 1.0, 0

    dit_s = 1.2 / float(wpm)
    dit_hops = float(dit_s) / float(hop_s)
    if dit_hops <= 0.5:
        return "", 1.0, 0
    pieces, piece_costs, piece_alnum, unknown_count = _decode_runs_build_pieces(
        runs,
        dit_hops=float(dit_hops),
    )
    if not pieces:
        return "", 1.0, 0
    total_alnum = int(sum(piece_alnum))
    if total_alnum <= 0:
        return "", 1.0, 0
    best_i = _best_prefix_by_avg_cost(
        piece_costs=piece_costs,
        piece_alnum=piece_alnum,
        min_keep_alnum=2,
    )
    text = "".join(pieces[:best_i]).replace("  ", " ").strip()
    if not text:
        return "", 1.0, 0
    mean_cost = float(np.mean(np.asarray(piece_costs[:best_i], dtype=np.float32)))
    unknown_ratio = float(unknown_count) / float(max(1, total_alnum))
    cost = float(np.clip(mean_cost + 0.25 * unknown_ratio, 0.0, 1.0))
    alnum = "".join(ch for ch in text if ch.isalnum())
    return text, float(cost), int(len(alnum))


def gglike_decode_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    analysis_s: float = 3.0,
    freq_min_hz: float = 200.0,
    freq_max_hz: float = 1200.0,
    wpm_min: int = 5,
    wpm_max: int = 55,
    floor_window_s: float = 1.2,
    on_threshold: float = 2.6,
    off_threshold: float = 1.7,
) -> GgLikeDecodeResult:
    x4 = _resample_mono(
        samples,
        sample_rate_in=int(sample_rate),
        sample_rate_out=4000,
    )
    sr = 4000
    if x4.size > 0:
        x4 = (x4 - float(np.mean(x4))).astype(np.float32, copy=False)
        scale = float(np.percentile(np.abs(x4), 95))
        if scale > 1e-9:
            x4 = (x4 / scale).astype(np.float32, copy=False)
    pitch = _stfft_estimate_pitch_hz(
        x4,
        sample_rate=sr,
        f_min_hz=float(freq_min_hz),
        f_max_hz=float(freq_max_hz),
        history_s=float(analysis_s),
        fft_size=512,
        fft_step=128,
    )
    if pitch <= 0.0:
        return GgLikeDecodeResult(
            text="",
            confidence=0.0,
            pitch_hz=0.0,
            speed_wpm=0.0,
            cost=1.0,
        )

    x4 = _bandpass_mono(
        x4,
        sample_rate=sr,
        low_hz=float(max(50.0, float(pitch) - 160.0)),
        high_hz=float(min(1800.0, float(pitch) + 160.0)),
        order=4,
    )

    power, hop_s = _goertzel_power_series(
        x4,
        sample_rate=sr,
        frequency_hz=float(pitch),
        window_n=64,
        hop_n=16,
    )
    if power.size == 0:
        return GgLikeDecodeResult(
            text="",
            confidence=0.0,
            pitch_hz=float(pitch),
            speed_wpm=0.0,
            cost=1.0,
        )

    rise = float(max(0.2, float(floor_window_s)))
    fall = float(max(0.08, rise / 4.0))
    floor = _adaptive_noise_floor(
        power,
        hop_s=float(hop_s),
        rise_time_s=float(rise),
        fall_time_s=float(fall),
    )
    eps = 1e-12
    log_ratio = (np.log(power + eps) - np.log(floor + eps)).astype(
        np.float32,
        copy=False,
    )
    log_ratio = _ema_smooth(
        log_ratio,
        hop_s=float(hop_s),
        tau_s=0.018,
    )
    segments = _activity_slices(
        log_ratio,
        hop_s=float(hop_s),
        low_threshold=float(np.log(1.25)),
        margin_s=0.55,
        merge_gap_s=0.30,
        min_len_s=0.8,
        keep_top_k=4,
    )
    if not segments:
        return GgLikeDecodeResult(
            text="",
            confidence=0.0,
            pitch_hz=float(pitch),
            speed_wpm=0.0,
            cost=1.0,
        )

    p95 = float(np.percentile(log_ratio, 95))
    p99 = float(np.percentile(log_ratio, 99))
    base_on = float(np.log(max(1.2, float(on_threshold))))
    base_off = float(np.log(max(1.05, float(off_threshold))))
    cand_on: list[float] = [
        float(base_on),
        float(np.clip(p95, 0.55, 2.20)),
        float(np.clip(0.5 * (p95 + p99), 0.60, 2.40)),
        float(np.clip(p99 * 0.85, 0.65, 2.60)),
        0.85,
        1.05,
        1.25,
        1.45,
        1.70,
    ]
    cand_on = sorted({round(float(v), 3) for v in cand_on if float(v) >= 0.45})

    best_text = ""
    best_cost = 1.0
    best_score = 1.0
    best_wpm = 0.0
    for th_on in cand_on:
        th_off = float(max(float(base_off), float(th_on) - 0.35))
        for wpm in range(int(wpm_min), int(wpm_max) + 1):
            merged_text, weighted_cost, total_alnum, text_score = (
                _gglike_decode_segments_for_params(
                    log_ratio,
                    segments,
                    hop_s=float(hop_s),
                    on_threshold=float(th_on),
                    off_threshold=float(th_off),
                    wpm=float(wpm),
                )
            )
            if total_alnum <= 0:
                continue
            if float(text_score) < 0.35:
                continue

            score = float(weighted_cost)
            score = float(min(1.0, score + 0.25 * (1.0 - float(text_score))))
            if total_alnum < 6:
                score = float(min(1.0, score + 0.08))
            if total_alnum < 3:
                score = float(min(1.0, score + 0.15))
            score = float(min(1.0, score + float(_ei_ratio_penalty(merged_text))))
            if float(wpm) < 18.0:
                score = float(min(1.0, score + 0.06 * (18.0 - float(wpm)) / 18.0))

            if score < float(best_score):
                best_score = float(score)
                best_cost = float(weighted_cost)
                best_wpm = float(wpm)
                best_text = str(merged_text)
    conf = float(np.clip(1.0 - float(best_cost), 0.0, 1.0))
    filtered_text, filtered_conf = _filter_decoded_text(best_text, conf)
    return GgLikeDecodeResult(
        text=filtered_text,
        confidence=float(filtered_conf),
        pitch_hz=float(pitch),
        speed_wpm=float(best_wpm),
        cost=float(best_cost),
    )


@dataclass(frozen=True, slots=True)
class GgDecodeResult:
    text: str
    confidence: float
    pitch_hz: float
    speed_wpm: float
    cost: float
    signal_threshold: float


@dataclass(frozen=True, slots=True)
class GgStreamResult:
    text: str
    confidence: float
    pitch_hz: float
    speed_wpm: float
    cost: float
    signal_threshold: float


@dataclass(slots=True)
class _GgInterval:
    signal: int = 0
    start: float = 0.0
    end: float = 0.0
    avg: float = 0.0
    length: float = 0.0
    type: int = 0


def _ring_write(buf: np.ndarray, head: int, data: np.ndarray) -> int:
    v = np.asarray(data, dtype=np.float32)
    if v.size == 0:
        return int(head)
    n = int(buf.size)
    if n <= 0:
        return 0
    h0 = int(head) % n
    end = h0 + int(v.size)
    if end <= n:
        buf[h0:end] = v
        return int(end % n)
    first = n - h0
    buf[h0:] = v[:first]
    rest = int(v.size) - first
    if rest > 0:
        buf[:rest] = v[first:]
    return int(rest % n)


def _ring_chronological(buf: np.ndarray, head: int) -> np.ndarray:
    n = int(buf.size)
    if n == 0:
        return np.zeros((0,), dtype=np.float32)
    h = int(head) % n
    if h == 0:
        return np.asarray(buf, dtype=np.float32)
    return np.concatenate((buf[h:], buf[:h])).astype(np.float32, copy=False)


class _GgFirstOrderHighPass:
    def __init__(self, *, cutoff_hz: float, sample_rate: float) -> None:
        fc = float(cutoff_hz)
        fs = float(sample_rate)
        th = 2.0 * float(np.pi) * fc / fs
        g = float(np.cos(th)) / float(1.0 + float(np.sin(th)))
        self._a0 = (1.0 + g) / 2.0
        self._a1 = -((1.0 + g) / 2.0)
        self._b1 = -g
        self._x1 = 0.0
        self._y1 = 0.0

    def process_inplace(self, x: np.ndarray) -> None:
        v = np.asarray(x, dtype=np.float32)
        a0 = float(self._a0)
        a1 = float(self._a1)
        b1 = float(self._b1)
        x1 = float(self._x1)
        y1 = float(self._y1)
        for i in range(int(v.size)):
            xn = float(v[i])
            yn = a0 * xn + a1 * x1 - b1 * y1
            v[i] = float(yn)
            x1 = xn
            y1 = yn
        self._x1 = float(x1)
        self._y1 = float(y1)


class _GgSTFFT:
    def __init__(
        self,
        *,
        sample_rate: int,
        fft_size: int,
        fft_step: int,
        history_s: float,
    ) -> None:
        self._sample_rate = int(sample_rate)
        self._fft_size = int(fft_size)
        self._fft_step = int(fft_step)
        history_samples = int(round(float(history_s) * float(self._sample_rate)))
        history_samples = max(self._fft_size, history_samples)

        n = int(self._fft_size)
        self._hamming = (0.54 - 0.46 * np.cos((2.0 * np.pi * np.arange(n)) / n)).astype(
            np.float32,
            copy=False,
        )
        self._history = np.zeros((history_samples,), dtype=np.float32)
        self._history_head = 0

        steps = 1 + (history_samples - self._fft_size) // int(self._fft_step)
        steps = max(1, int(steps))
        self._spectrogram = np.zeros((steps, self._fft_size), dtype=np.float32)
        self._spectrogram_head = 0
        self._needed = int(self._fft_step)

    def process(self, samples: np.ndarray) -> None:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return
        self._history_head = _ring_write(self._history, self._history_head, x)
        self._needed -= int(x.size)
        while int(self._needed) <= 0:
            self._filter(self._history_head - int(self._fft_size))
            self._spectrogram_head += 1
            if self._spectrogram_head >= int(self._spectrogram.shape[0]):
                self._spectrogram_head = 0
            self._needed += int(self._fft_step)

    def pitch(self, f_min_hz: float, f_max_hz: float) -> float:
        n = int(self._fft_size)
        ns = int(self._spectrogram.shape[0])
        df = float(self._sample_rate) / float(n)
        max_signal = 0.0
        best_pitch = 0.0
        for j in range(0, n // 2):
            f = float(j) * df
            if f < float(f_min_hz) or f > float(f_max_hz):
                continue
            cur_signal = 0.0
            ih = int(self._spectrogram_head) + ns // 2
            if ih >= ns:
                ih = 0
            for _ in range(ns // 2):
                cur_signal += float(self._spectrogram[ih, j])
                ih += 1
                if ih >= ns:
                    ih = 0
            if cur_signal > max_signal:
                max_signal = cur_signal
                best_pitch = f
        return float(best_pitch)

    def _filter(self, idx: int) -> None:
        hist = self._history
        nh = int(hist.size)
        n = int(self._fft_size)
        i0 = int(idx)
        if i0 < 0:
            i0 += nh
        if i0 + n <= nh:
            frame = hist[i0 : i0 + n]
        else:
            a = hist[i0:]
            b = hist[: max(0, n - a.size)]
            frame = np.concatenate((a, b)).astype(np.float32, copy=False)
        win = frame * self._hamming
        spec = np.fft.fft(win.astype(np.float64, copy=False))
        power = (np.real(spec) ** 2 + np.imag(spec) ** 2).astype(np.float32, copy=False)
        self._spectrogram[self._spectrogram_head, :] = power


class _GgGoertzelRunningFIR:
    def __init__(
        self,
        *,
        sample_rate: int,
        window_samples: int,
        history_s: float,
    ) -> None:
        self._sample_rate = float(sample_rate)
        self._window = int(window_samples)
        history_samples = int(round(float(history_s) * float(sample_rate)))
        history_samples = max(int(self._window), history_samples)
        self._history = np.zeros((history_samples,), dtype=np.float32)
        self._history_head = 0
        nf = max(1, int(history_samples - int(self._window)))
        self._filtered = np.zeros((nf,), dtype=np.float32)
        self._filtered_head = 0
        self._processed = 0
        n = int(self._window)
        self._hamming = (0.54 - 0.46 * np.cos((2.0 * np.pi * np.arange(n)) / n)).astype(
            np.float32,
            copy=False,
        )
        self._coeff = 0.0
        self._cos = 0.0
        self._sin = 0.0
        self._kernel_re = np.zeros((n,), dtype=np.float32)
        self._kernel_im = np.zeros((n,), dtype=np.float32)
        self._overlap = np.zeros((max(0, n - 1),), dtype=np.float32)
        self._freq_hz = 0.0

    def process(self, samples: np.ndarray, *, frequency_hz: float) -> None:
        self._set_frequency(float(frequency_hz))
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return
        nw = int(self._window)
        nf = int(self._filtered.size)

        self._history_head = _ring_write(self._history, self._history_head, x)

        x_ext = x
        if int(self._overlap.size) > 0:
            x_ext = np.concatenate((self._overlap, x)).astype(np.float32, copy=False)
        re = np.convolve(x_ext, self._kernel_re, mode="valid").astype(
            np.float32,
            copy=False,
        )
        im = np.convolve(x_ext, self._kernel_im, mode="valid").astype(
            np.float32,
            copy=False,
        )
        power = (re * re + im * im).astype(np.float32, copy=False)

        processed_before = int(self._processed)
        self._processed = processed_before + int(x.size)
        start_idx = max(0, int(nw - processed_before - 1))
        if start_idx < int(power.size):
            out = power[start_idx:]
            self._filtered_head = _ring_write(self._filtered, self._filtered_head, out)
            self._filtered_head %= max(1, nf)

        if int(self._overlap.size) > 0:
            self._overlap = x_ext[-int(self._overlap.size) :].astype(
                np.float32,
                copy=False,
            )

    def recompute(self, *, frequency_hz: float) -> None:
        self._set_frequency(float(frequency_hz))
        hist = _ring_chronological(self._history, self._history_head)
        if hist.size <= int(self._window):
            self._filtered.fill(0.0)
            self._filtered_head = 0
            self._processed = int(hist.size)
            return
        x_ext = hist
        if int(self._overlap.size) > 0:
            self._overlap = x_ext[-int(self._overlap.size) :].astype(
                np.float32,
                copy=False,
            )
        re = np.convolve(x_ext, self._kernel_re, mode="valid").astype(
            np.float32,
            copy=False,
        )
        im = np.convolve(x_ext, self._kernel_im, mode="valid").astype(
            np.float32,
            copy=False,
        )
        power = (re * re + im * im).astype(np.float32, copy=False)
        if int(power.size) >= int(self._filtered.size) + 1:
            self._filtered[:] = power[1 : 1 + int(self._filtered.size)]
        else:
            need = int(self._filtered.size)
            out = np.zeros((need,), dtype=np.float32)
            tail = power[1:]
            out[: int(min(need, tail.size))] = tail[: int(min(need, tail.size))]
            self._filtered[:] = out
        self._filtered_head = 0
        self._processed = int(hist.size)

    def filtered(self) -> np.ndarray:
        nf = int(self._filtered.size)
        out = np.empty((nf,), dtype=np.float32)
        j = int(self._filtered_head)
        for i in range(nf):
            out[i] = float(self._filtered[j])
            j += 1
            if j >= nf:
                j = 0
        return out

    def _set_frequency(self, frequency_hz: float) -> None:
        if abs(float(frequency_hz) - float(self._freq_hz)) < 1e-6:
            return
        self._freq_hz = float(frequency_hz)
        normalized = float(frequency_hz) / float(self._sample_rate)
        w = 2.0 * float(np.pi) * normalized
        wr = float(np.cos(w))
        wi = float(np.sin(w))
        self._coeff = 2.0 * wr
        self._cos = wr
        self._sin = wi

        n = int(self._window)
        idx = np.arange(n, dtype=np.float64)
        ang = (
            2.0 * float(np.pi) * float(frequency_hz) / float(self._sample_rate)
        ) * idx
        cosv = np.cos(ang)
        sinv = np.sin(ang)
        a = (self._hamming.astype(np.float64, copy=False) * cosv).astype(
            np.float32,
            copy=False,
        )
        b = (-self._hamming.astype(np.float64, copy=False) * sinv).astype(
            np.float32,
            copy=False,
        )
        self._kernel_re = a[::-1].astype(np.float32, copy=False)
        self._kernel_im = b[::-1].astype(np.float32, copy=False)

    def _filter(self, idx: int) -> float:
        hist = self._history
        nh = int(hist.size)
        i0 = int(idx)
        if i0 < 0:
            i0 += nh
        sprev = 0.0
        sprev2 = 0.0
        coeff = float(self._coeff)
        cosv = float(self._cos)
        sinv = float(self._sin)
        win = self._hamming
        n = int(self._window)
        for i in range(n):
            s = float(win[i]) * float(hist[i0]) + coeff * sprev - sprev2
            i0 += 1
            if i0 >= nh:
                i0 = 0
            sprev2 = sprev
            sprev = s
        real = sprev * cosv - sprev2
        imag = -sprev * sinv
        return float(real * real + imag * imag)


class _GgLinearResampler:
    def __init__(self, *, sample_rate_in: int, sample_rate_out: int) -> None:
        self._sr_in = float(sample_rate_in)
        self._sr_out = float(sample_rate_out)
        self._step = self._sr_in / self._sr_out
        self._t = 0.0
        self._prev = 0.0
        self._has_prev = False

    def process(self, x: np.ndarray) -> np.ndarray:
        src = np.asarray(x, dtype=np.float32)
        if src.size == 0:
            return np.zeros((0,), dtype=np.float32)
        if not self._has_prev:
            self._prev = float(src[0])
            self._has_prev = True
        samples = np.concatenate(
            (
                np.asarray([self._prev], dtype=np.float32),
                src.astype(np.float32, copy=False),
            )
        )
        n = int(samples.size)
        out: list[float] = []
        t = float(self._t)
        step = float(self._step)
        while True:
            i = int(t)
            if i + 1 >= n:
                break
            frac = float(t - i)
            y = (1.0 - frac) * float(samples[i]) + frac * float(samples[i + 1])
            out.append(float(y))
            t += step
        self._t = float(t - (n - 1))
        self._prev = float(samples[-1])
        return np.asarray(out, dtype=np.float32)


class GgMorseStreamDecoder:
    def __init__(
        self,
        *,
        sample_rate_in: int,
        history_s: float = 3.0,
        samples_per_frame: int = 128,
        frequency_hz: float = -1.0,
        speed_wpm: float = -1.0,
        freq_min_hz: float = 200.0,
        freq_max_hz: float = 1200.0,
        apply_highpass: bool = True,
        wpm_min: int = 5,
        wpm_max: int = 55,
        coarse_wpm_step: int = 10,
        min_on_dits: float = 0.4,
        min_off_dits: float = 0.25,
        max_on_dits: float = 12.0,
        update_cost_gate: float = 1.0,
        emit_cost_gate: float = 0.35,
        wpm_smooth_alpha: float = 0.2,
        full_search_period_frames: int = 4,
        tracking_level_delta: int = 10,
    ) -> None:
        self._base_sr = 4000
        self._history_s = float(history_s)
        self._samples_per_frame = int(samples_per_frame)
        self._params_frequency_hz = float(frequency_hz)
        self._params_speed_wpm = float(speed_wpm)
        self._freq_min_hz = float(freq_min_hz)
        self._freq_max_hz = float(freq_max_hz)
        self._apply_highpass = bool(apply_highpass)
        self._wpm_min = int(wpm_min)
        self._wpm_max = int(wpm_max)
        self._coarse_wpm_step = int(coarse_wpm_step)
        self._min_on_dits = float(min_on_dits)
        self._min_off_dits = float(min_off_dits)
        self._max_on_dits = float(max_on_dits)
        self._update_cost_gate = float(update_cost_gate)
        self._emit_cost_gate = float(emit_cost_gate)
        self._wpm_smooth_alpha = float(wpm_smooth_alpha)
        self._full_search_period_frames = int(max(1, full_search_period_frames))
        self._tracking_level_delta = int(max(2, tracking_level_delta))

        self._resampler: _GgLinearResampler | None = None
        if int(sample_rate_in) != int(self._base_sr):
            self._resampler = _GgLinearResampler(
                sample_rate_in=int(sample_rate_in),
                sample_rate_out=int(self._base_sr),
            )

        pow2_for_10hz = 1
        while pow2_for_10hz < int(self._base_sr / 10):
            pow2_for_10hz *= 2
        pow2_for_50hz = 1
        while pow2_for_50hz < int(self._base_sr / 50):
            pow2_for_50hz *= 2

        self._stfft = _GgSTFFT(
            sample_rate=int(self._base_sr),
            fft_size=int(pow2_for_10hz),
            fft_step=int(self._samples_per_frame),
            history_s=float(self._history_s),
        )
        self._goertzel = _GgGoertzelRunningFIR(
            sample_rate=int(self._base_sr),
            window_samples=int(pow2_for_50hz),
            history_s=float(self._history_s),
        )
        self._hp: _GgFirstOrderHighPass | None = None
        if self._apply_highpass:
            self._hp = _GgFirstOrderHighPass(
                cutoff_hz=float(self._freq_min_hz),
                sample_rate=float(self._base_sr),
            )

        self._buffer = np.zeros((0,), dtype=np.float32)
        self._rx: list[str] = []
        self._rx_emitted = 0
        self._cur_letter = ""
        self._last_interval = _GgInterval()

        self._estimated_pitch_hz = 0.0
        self._estimated_speed_wpm = 0.0
        self._signal_threshold = 0.0
        self._frames_with_cur_speed = 0
        self._speed_for_frames = 0.0
        self._frames_since_full_search = 0
        self._last_cost = 1.0
        self._last_good: GgStreamResult | None = None

        self._alphabet_01 = self._build_alphabet_01()

    def feed(self, samples: np.ndarray) -> GgStreamResult:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return self._result("")
        if self._resampler is not None:
            x = self._resampler.process(x)
        if x.size == 0:
            return self._result("")
        self._buffer = np.concatenate((self._buffer, x)).astype(np.float32, copy=False)

        while int(self._buffer.size) >= int(self._samples_per_frame):
            frame = self._buffer[: self._samples_per_frame].astype(
                np.float32,
                copy=False,
            )
            self._buffer = self._buffer[self._samples_per_frame :].astype(
                np.float32,
                copy=False,
            )
            self._process_frame(frame)

        new_text = "".join(self._rx[self._rx_emitted :])
        self._rx_emitted = int(len(self._rx))
        return self._result(new_text)

    def flush(self, *, tail_s: float = 0.6) -> GgStreamResult:
        n = int(round(float(tail_s) * float(self._base_sr)))
        if n <= 0:
            return self._result("")
        zeros = np.zeros((n,), dtype=np.float32)
        return self.feed(zeros)

    def get_last_good(self) -> GgStreamResult | None:
        return self._last_good

    def _process_frame(self, frame: np.ndarray) -> None:
        x = frame.astype(np.float32, copy=True)
        if self._hp is not None:
            self._hp.process_inplace(x)
        self._stfft.process(x)
        frequency_hz = float(self._params_frequency_hz)
        speed_wpm = float(self._params_speed_wpm)
        if frequency_hz <= 0.0:
            frequency_hz = float(
                self._stfft.pitch(
                    self._freq_min_hz,
                    self._freq_max_hz,
                )
            )
        if abs(float(frequency_hz) - float(self._estimated_pitch_hz)) > 50.0:
            self._goertzel.recompute(frequency_hz=float(frequency_hz))
            self._rx.append("\n")
            self._last_interval = _GgInterval()
            self._cur_letter = ""
        self._estimated_pitch_hz = float(frequency_hz)
        self._goertzel.process(x, frequency_hz=float(frequency_hz))
        filtered = self._goertzel.filtered()
        do_full = (
            float(speed_wpm) > 0.0
            or float(self._estimated_speed_wpm) <= 0.0
            or int(self._frames_since_full_search)
            >= int(self._full_search_period_frames)
            or float(self._last_cost) >= float(self._update_cost_gate)
        )
        if do_full:
            best_cost, best_level, best_speed, best_intervals, n_down = (
                self._analyze_best(filtered, speed_wpm=-1.0, tracking=False)
            )
            self._frames_since_full_search = 0
        else:
            best_cost, best_level, best_speed, best_intervals, n_down = (
                self._analyze_best(
                    filtered,
                    speed_wpm=float(self._estimated_speed_wpm),
                    tracking=True,
                )
            )
            if float(best_cost) >= float(self._update_cost_gate):
                best_cost, best_level, best_speed, best_intervals, n_down = (
                    self._analyze_best(filtered, speed_wpm=-1.0, tracking=False)
                )
                self._frames_since_full_search = 0

        self._frames_since_full_search += 1
        self._last_cost = float(best_cost)
        if best_intervals is None:
            return
        if float(best_cost) >= float(self._update_cost_gate):
            return

        self._estimated_speed_wpm, self._frames_with_cur_speed = self._update_speed(
            estimated=float(5 + best_speed),
        )
        self._signal_threshold = 0.01 * float(best_level)

        before_len = int(len(self._rx))
        self._emit_from_intervals(
            intervals=best_intervals,
            best_cost=float(best_cost),
            n_downsample=int(n_down),
        )
        if int(len(self._rx)) > int(before_len) and float(best_cost) < float(
            self._emit_cost_gate
        ):
            self._last_good = self._result("".join(self._rx[before_len:]))

    def _analyze_best(
        self,
        filtered: np.ndarray,
        *,
        speed_wpm: float,
        tracking: bool,
    ) -> tuple[float, int, int, list[_GgInterval] | None, int]:
        base_rate = int(self._base_sr)
        window_samples = int(round(float(self._history_s) * float(base_rate)))
        n_frames_window = int(window_samples // int(self._samples_per_frame))
        f = np.asarray(filtered, dtype=np.float32)
        window_to_analyze = int(window_samples)
        n_samples = int(f.size)
        n_down = 1
        limit = int(500 * float(self._history_s))
        while (n_samples % 2 == 0) and (window_to_analyze > limit):
            n_down *= 2
            n_samples //= 2
            window_to_analyze //= 2
        if n_samples <= 8:
            return 1e6, 0, 0, None, n_down
        trim = int(n_samples * n_down)
        y = (
            np.asarray(f[:trim], dtype=np.float32)
            .reshape((n_samples, int(n_down)))
            .mean(axis=1)
            .astype(np.float32, copy=False)
        )
        mean = float(np.mean(y)) if int(y.size) > 0 else 0.0

        best_cost = 1e6
        best_level = 0
        best_speed = 0
        best_intervals: list[_GgInterval] | None = None

        wpm_min = int(max(5, self._wpm_min))
        wpm_max = int(min(55, self._wpm_max))
        s0 = int(max(0, wpm_min - 5))
        s1 = int(max(0, wpm_max - 5))
        ds = int(max(1, self._coarse_wpm_step))
        n_modes = 2

        if bool(tracking) and float(speed_wpm) > 0.0 and float(speed_wpm) < 100.0:
            s0 = s1 = int(round(float(speed_wpm) - 5.0))
            ds = 1
            n_modes = 1

        for mode in range(int(n_modes)):
            if mode == 1:
                s0 = int(
                    min(
                        max(0.0, round(float(self._estimated_speed_wpm) - 5.0 - 2.0)),
                        50.0,
                    )
                )
                s1 = int(
                    min(
                        max(0.0, round(float(self._estimated_speed_wpm) - 5.0 + 2.0)),
                        50.0,
                    )
                )
                ds = 1

            l_old = int(
                min(
                    max(20.0, 100.0 * float(self._signal_threshold)),
                    80.0,
                )
            )
            if bool(tracking):
                delta = int(self._tracking_level_delta)
                l0 = int(l_old - delta)
                l1 = int(l_old + delta)
                dl = 2
            else:
                l0 = 10 if mode == 0 else int(l_old - 10)
                l1 = 90 if mode == 0 else int(l_old + 10)
                dl = 20 if mode == 0 else 2

            s0_clamped = int(max(s0, int(max(0, wpm_min - 5))))
            s1_clamped = int(min(s1, int(max(0, wpm_max - 5))))
            for s_idx in range(int(s0_clamped), int(min(55, s1_clamped + 1)), int(ds)):
                wpm = float(5 + s_idx)
                lendot_samples = float(base_rate) * (1e-3 * 60000.0 / (50.0 * wpm))
                lendot_samples /= float(n_down)
                for level_idx in range(int(l0), int(l1 + 1), int(dl)):
                    level = (0.01 * float(mean)) * float(level_idx)
                    intervals, cost = self._intervals_and_cost(
                        y,
                        level=float(level),
                        lendot_samples=float(lendot_samples),
                    )
                    if cost < best_cost:
                        best_cost = float(cost)
                        best_level = int(level_idx)
                        best_speed = int(s_idx)
                        best_intervals = intervals

        _ = n_frames_window
        return (
            float(best_cost),
            int(best_level),
            int(best_speed),
            best_intervals,
            int(n_down),
        )

    def _intervals_and_cost(
        self,
        y: np.ndarray,
        *,
        level: float,
        lendot_samples: float,
    ) -> tuple[list[_GgInterval], float]:
        n_samples = int(y.size)
        if n_samples <= 1 or float(lendot_samples) <= 0.0:
            return [], 1e6
        intervals = self._build_intervals(
            y,
            level=float(level),
            lendot_samples=float(lendot_samples),
        )
        intervals = self._morph_intervals(
            intervals,
            lendot_samples=float(lendot_samples),
        )
        if len(intervals) < 3:
            return intervals, 1e6
        avg_dot, avg_dah = self._estimate_dot_dah(intervals)
        self._normalize_intervals(
            intervals,
            lendot_samples=float(lendot_samples),
            avg_dot=float(avg_dot),
            avg_dah=float(avg_dah),
        )
        cost = self._compute_cost(intervals, avg_dot=avg_dot, avg_dah=avg_dah)
        return intervals, float(cost)

    def _morph_intervals(
        self,
        intervals: list[_GgInterval],
        *,
        lendot_samples: float,
    ) -> list[_GgInterval]:
        if not intervals:
            return []

        min_off = float(max(0.0, self._min_off_dits))
        min_on = float(max(0.0, self._min_on_dits))
        max_on = float(max(1.0, self._max_on_dits))

        stitched: list[_GgInterval] = []
        i = 0
        n = int(len(intervals))
        while i < n:
            cur = intervals[i]
            if (
                0 < i < n - 1
                and int(cur.signal) == 0
                and float(cur.length) < float(min_off)
                and int(intervals[i - 1].signal) == 1
                and int(intervals[i + 1].signal) == 1
            ):
                left = stitched.pop() if stitched else intervals[i - 1]
                right = intervals[i + 1]
                start = float(left.start)
                end = float(right.end)
                left_len = float(left.end - left.start)
                mid_len = float(cur.end - cur.start)
                right_len = float(right.end - right.start)
                denom = float(max(1e-6, left_len + mid_len + right_len))
                avg = (
                    float(left.avg) * left_len
                    + float(cur.avg) * mid_len
                    + float(right.avg) * right_len
                ) / denom
                merged = _GgInterval(
                    signal=1,
                    start=float(start),
                    end=float(end),
                    avg=float(avg),
                )
                merged.length = float(
                    (merged.end - merged.start) / float(lendot_samples)
                )
                stitched.append(merged)
                i += 2
                continue
            stitched.append(cur)
            i += 1

        normalized: list[_GgInterval] = []
        for it in stitched:
            signal = int(it.signal)
            length = float(it.length)
            if signal == 1 and length > float(max_on):
                signal = 0
            if signal == 1 and length < float(min_on):
                signal = 0

            if not normalized:
                normalized.append(
                    _GgInterval(
                        signal=int(signal),
                        start=float(it.start),
                        end=float(it.end),
                        avg=float(it.avg),
                        length=float(it.length),
                        type=int(it.type),
                    )
                )
                continue

            prev = normalized[-1]
            if int(prev.signal) == int(signal):
                prev_len = float(prev.end - prev.start)
                cur_len = float(it.end - it.start)
                denom = float(max(1e-6, prev_len + cur_len))
                prev.avg = (
                    float(prev.avg) * prev_len + float(it.avg) * cur_len
                ) / denom
                prev.end = float(it.end)
                prev.length = float((prev.end - prev.start) / float(lendot_samples))
            else:
                normalized.append(
                    _GgInterval(
                        signal=int(signal),
                        start=float(it.start),
                        end=float(it.end),
                        avg=float(it.avg),
                        length=float(it.length),
                        type=int(it.type),
                    )
                )

        for it in normalized:
            if int(it.signal) == 0:
                it.type = 0
            else:
                it.type = 1 if float(it.length) > 2.0 else 0
        return normalized

    def _build_intervals(
        self,
        y: np.ndarray,
        *,
        level: float,
        lendot_samples: float,
    ) -> list[_GgInterval]:
        n_samples = int(y.size)
        if n_samples <= 0 or float(lendot_samples) <= 0.0:
            return []
        v = np.asarray(y, dtype=np.float32)
        mask = v > float(level)
        if n_samples == 1:
            it = _GgInterval(
                signal=int(mask[0]),
                start=0.0,
                end=1.0,
                avg=float(v[0]),
                length=float(1.0 / float(lendot_samples)),
                type=0,
            )
            it.type = 1 if int(it.signal) == 1 and float(it.length) > 2.0 else 0
            return [it]

        changes = np.flatnonzero(mask[1:] != mask[:-1]).astype(np.int64, copy=False) + 1
        starts = np.concatenate((np.asarray([0], dtype=np.int64), changes)).astype(
            np.int64,
            copy=False,
        )
        ends = np.concatenate(
            (changes, np.asarray([n_samples], dtype=np.int64))
        ).astype(np.int64, copy=False)
        seg_signal = mask[starts].astype(np.int32, copy=False)
        seg_len = (ends - starts).astype(np.float32, copy=False) / float(lendot_samples)

        csum = np.concatenate((np.asarray([0.0], dtype=np.float64), np.cumsum(v)))
        seg_sum = (csum[ends] - csum[starts]).astype(np.float64, copy=False)
        denom = np.maximum(1.0, (ends - starts).astype(np.float64, copy=False))
        seg_avg = (seg_sum / denom).astype(np.float32, copy=False)

        intervals: list[_GgInterval] = []
        for sig, st, en, av, ln in zip(
            seg_signal.tolist(),
            starts.tolist(),
            ends.tolist(),
            seg_avg.tolist(),
            seg_len.tolist(),
            strict=True,
        ):
            it = _GgInterval(
                signal=int(sig),
                start=float(st),
                end=float(en),
                avg=float(av),
            )
            it.length = float(ln)
            it.type = 0 if int(sig) == 0 else (1 if float(ln) > 2.0 else 0)
            intervals.append(it)
        return intervals

    def _estimate_dot_dah(self, intervals: list[_GgInterval]) -> tuple[float, float]:
        n_intervals = int(len(intervals))
        n_dots = 0
        avg_dot = 0.0
        n_dahs = 0
        avg_dah = 0.0
        for i in range(1, n_intervals - 1):
            it = intervals[i]
            if int(it.signal) == 0:
                continue
            if int(it.type) == 0:
                n_dots += 1
                avg_dot += float(it.length)
            else:
                n_dahs += 1
                avg_dah += float(it.length)
        dot = (avg_dot / n_dots) if n_dots > 0 else 1.0
        dah = (avg_dah / n_dahs) if n_dahs > 0 else 3.0
        return float(dot), float(dah)

    def _normalize_intervals(
        self,
        intervals: list[_GgInterval],
        *,
        lendot_samples: float,
        avg_dot: float,
        avg_dah: float,
    ) -> None:
        n_intervals = int(len(intervals))
        for i in range(1, n_intervals - 1):
            it = intervals[i]
            if int(it.signal) == 0:
                continue
            mid = 0.5 * (float(it.start) + float(it.end))
            if int(it.type) == 0:
                it.length = float(it.length) * (1.0 / float(avg_dot))
            else:
                it.length = float(it.length) * (3.0 / float(avg_dah))
            left = intervals[i - 1]
            right = intervals[i + 1]
            left_end = float(mid - 0.5 * float(it.length) * float(lendot_samples))
            right_start = float(mid + 0.5 * float(it.length) * float(lendot_samples))
            left.end = it.start = float(left_end)
            it.end = right.start = float(right_start)
            left.length = float(left.end - left.start) / float(lendot_samples)
            right.length = float(right.end - right.start) / float(lendot_samples)

    def _compute_cost(
        self,
        intervals: list[_GgInterval],
        *,
        avg_dot: float,
        avg_dah: float,
    ) -> float:
        n_intervals = int(len(intervals))
        n_dots = 0
        cost_dots = 0.0
        n_dahs = 0
        cost_dahs = 0.0
        n_spaces = 0
        cost_spaces = 0.0
        for i in range(1, n_intervals - 1):
            it = intervals[i]
            if int(it.signal) == 0:
                it.type = 0
                if float(it.length) < 8.0:
                    c1 = (float(it.length) - 1.0) ** 2
                    c3 = (float(it.length) - 3.0) ** 2
                    c7 = (float(it.length) - 7.0) ** 2
                    if c1 < c3 and c1 < c7:
                        it.type = 1
                        cost_spaces += float(min(c1, c3, c7))
                        n_spaces += 1
                    elif c3 < c1 and c3 < c7:
                        it.type = 2
                    elif c7 < c1 and c7 < c3:
                        it.type = 3
                continue
            if int(it.type) == 0:
                n_dots += 1
                cost_dots += (float(it.length) - 1.0) ** 2
            else:
                n_dahs += 1
                cost_dahs += (float(it.length) - 3.0) ** 2
        if n_spaces == 0:
            n_spaces = 1
            cost_spaces = 100.0
        if n_dots < 1:
            n_dots = 1
            cost_dots = 100.0
        if n_dahs < 1:
            n_dahs = 1
            cost_dahs = 100.0
        cost = float(cost_dots) / float(n_dots)
        cost += float(cost_dahs) / float(n_dahs)
        cost += float(cost_spaces) / float(n_spaces)
        ratio = float(avg_dah) / float(max(1e-6, avg_dot))
        if ratio < 2.5 or ratio > 3.5:
            cost += 100.0
        return float(cost)

    def _emit_from_intervals(
        self,
        *,
        intervals: list[_GgInterval],
        best_cost: float,
        n_downsample: int,
    ) -> None:
        n_frames_window = int(
            round(
                float(self._history_s)
                * float(self._base_sr)
                / float(self._samples_per_frame)
            )
        )
        is_decoding = float(best_cost) < float(self._emit_cost_gate)
        w0 = int((2 * n_frames_window) // 6)
        w1 = int((2 * n_frames_window) // 6)
        if float(self._estimated_speed_wpm) >= 15.0:
            if int(self._frames_with_cur_speed) == int(n_frames_window):
                w1 = int((5 * n_frames_window) // 6)
            if int(self._frames_with_cur_speed) > int(n_frames_window):
                w0 = int((5 * n_frames_window) // 6)
                w1 = int((5 * n_frames_window) // 6)

        j = 0
        if not intervals:
            return
        before_len = int(len(self._rx))
        for w in range(int(w0), int(w1 + 1)):
            per_frame = int(self._samples_per_frame // max(1, int(n_downsample)))
            for i in range(int(per_frame)):
                s = int(w * int(per_frame) + i)
                while (j + 1 < len(intervals)) and (
                    float(s) >= float(intervals[j].end)
                ):
                    j += 1
                cur = intervals[j]
                if int(self._last_interval.signal) == int(cur.signal):
                    continue
                if is_decoding:
                    if int(cur.signal) == 1:
                        self._cur_letter += "1" if int(cur.type) == 1 else "0"
                    else:
                        if int(cur.type) in (0, 2, 3):
                            ch = self._alphabet_01.get(self._cur_letter, "?")
                            self._rx.append(ch)
                            self._cur_letter = ""
                        if int(cur.type) in (0, 3):
                            self._rx.append(" ")
                self._last_interval = _GgInterval(
                    signal=int(cur.signal),
                    start=float(cur.start),
                    end=float(cur.end),
                    avg=float(cur.avg),
                    length=float(cur.length),
                    type=int(cur.type),
                )
        _ = before_len

    def _update_speed(self, *, estimated: float) -> tuple[float, int]:
        alpha = float(np.clip(float(self._wpm_smooth_alpha), 0.0, 1.0))
        if float(self._estimated_speed_wpm) <= 0.0 or alpha <= 0.0:
            smoothed = float(estimated)
        else:
            smoothed = (1.0 - alpha) * float(self._estimated_speed_wpm) + alpha * float(
                estimated
            )

        if abs(float(self._speed_for_frames) - float(estimated)) > 2.0:
            self._frames_with_cur_speed = 0
        self._frames_with_cur_speed += 1
        self._speed_for_frames = float(estimated)
        return float(smoothed), int(self._frames_with_cur_speed)

    def _result(self, text: str) -> GgStreamResult:
        cost = float(min(1.0, float(self._last_cost)))
        conf = float(np.clip(1.0 - cost, 0.0, 1.0))
        return GgStreamResult(
            text=str(text),
            confidence=float(conf),
            pitch_hz=float(self._estimated_pitch_hz),
            speed_wpm=float(self._estimated_speed_wpm),
            cost=float(cost),
            signal_threshold=float(self._signal_threshold),
        )

    def _build_alphabet_01(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for ch, code in MorseDecoder.MORSE_CODE.items():
            if not code or code == " ":
                continue
            s01 = str(code).replace(".", "0").replace("-", "1")
            if s01:
                out[s01] = str(ch)
        return out


def gg_decode_mono(
    samples: np.ndarray,
    *,
    sample_rate: int,
    history_s: float = 3.0,
    frequency_hz: float = -1.0,
    speed_wpm: float = -1.0,
    freq_min_hz: float = 200.0,
    freq_max_hz: float = 1200.0,
    wpm_min: int = 5,
    wpm_max: int = 55,
    coarse_wpm_step: int = 10,
    min_on_dits: float = 0.4,
    min_off_dits: float = 0.25,
    max_on_dits: float = 12.0,
    update_cost_gate: float = 1.0,
    emit_cost_gate: float = 0.35,
    wpm_smooth_alpha: float = 0.2,
    full_search_period_frames: int = 4,
    tracking_level_delta: int = 10,
) -> GgDecodeResult:
    dec = GgMorseStreamDecoder(
        sample_rate_in=int(sample_rate),
        history_s=float(history_s),
        frequency_hz=float(frequency_hz),
        speed_wpm=float(speed_wpm),
        freq_min_hz=float(freq_min_hz),
        freq_max_hz=float(freq_max_hz),
        wpm_min=int(wpm_min),
        wpm_max=int(wpm_max),
        coarse_wpm_step=int(coarse_wpm_step),
        min_on_dits=float(min_on_dits),
        min_off_dits=float(min_off_dits),
        max_on_dits=float(max_on_dits),
        update_cost_gate=float(update_cost_gate),
        emit_cost_gate=float(emit_cost_gate),
        wpm_smooth_alpha=float(wpm_smooth_alpha),
        full_search_period_frames=int(full_search_period_frames),
        tracking_level_delta=int(tracking_level_delta),
    )
    first = dec.feed(np.asarray(samples, dtype=np.float32))
    seconds = float(np.asarray(samples, dtype=np.float32).size) / float(sample_rate)
    need = (2.0 / 3.0) * float(history_s) + 0.10
    tail_s = float(max(0.35, need - seconds))
    tail = dec.flush(tail_s=tail_s)
    text = " ".join((str(first.text) + str(tail.text)).strip().split())
    best = dec.get_last_good() or tail
    return GgDecodeResult(
        text=str(text),
        confidence=float(best.confidence),
        pitch_hz=float(best.pitch_hz),
        speed_wpm=float(best.speed_wpm),
        cost=float(best.cost),
        signal_threshold=float(best.signal_threshold),
    )


def _max_run_len(text: str) -> int:
    if not text:
        return 0
    max_run = 1
    run = 1
    for i in range(1, len(text)):
        if text[i] == text[i - 1]:
            run += 1
        else:
            max_run = max(max_run, run)
            run = 1
    return max(max_run, run)


def _is_repeated_ngram(text: str) -> bool:
    if len(text) < 10:
        return False
    if re.fullmatch(r"(.{2})\1{4,}", text) is not None:
        return True
    if re.fullmatch(r"(.{3})\1{3,}", text) is not None:
        return True
    return False


def _top2_char_ratio(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    top2 = sorted(counts.values(), reverse=True)[:2]
    return float(sum(top2)) / float(len(text))


def _token_repetition(collapsed: str) -> tuple[int, float, int]:
    tokens = re.findall(r"[A-Z0-9?]{1,4}", collapsed)
    if len(tokens) < 6:
        return int(len(tokens)), 0.0, 0
    counts: dict[str, int] = {}
    for t in tokens:
        counts[t] = counts.get(t, 0) + 1
    top_token, top_count = max(counts.items(), key=lambda kv: kv[1])
    return int(len(tokens)), float(top_count) / float(len(tokens)), int(len(top_token))


def _run3_ratio(text: str) -> float:
    if not text:
        return 0.0
    total = 0
    run = 1
    for i in range(1, len(text)):
        if text[i] == text[i - 1]:
            run += 1
        else:
            if run >= 3:
                total += run
            run = 1
    if run >= 3:
        total += run
    return float(total) / float(max(1, len(text)))


def _score_decoded_text(text: str) -> float:
    normalized = str(text).strip()
    if not normalized:
        return 0.0

    collapsed = re.sub(r"\s+", " ", normalized).strip().upper()
    compact = re.sub(r"\s+", "", collapsed)
    if not compact:
        return 0.0

    alnum = re.sub(r"[^A-Z0-9?]", "", compact)
    if not alnum:
        return 0.0

    unknown_ratio = float(alnum.count("?")) / float(max(1, len(alnum)))
    unique_chars = set(alnum)
    diversity = float(len(unique_chars)) / float(max(1, len(alnum)))

    max_run = _max_run_len(alnum)
    if _is_repeated_ngram(alnum):
        return 0.0
    token_count, token_ratio, top_token_len = _token_repetition(collapsed)
    run3_ratio = _run3_ratio(alnum)

    penalties: list[float] = []
    if unknown_ratio >= 0.35:
        penalties.append(min(0.8, (unknown_ratio - 0.35) * 2.0 + 0.35))
    if len(alnum) >= 12 and diversity <= 0.2:
        penalties.append(min(0.7, (0.2 - diversity) * 2.5 + 0.25))
    if len(alnum) >= 12 and max_run >= 8 and len(unique_chars) <= 3:
        penalties.append(0.85)
    if len(alnum) >= 20:
        top2_ratio = _top2_char_ratio(alnum)
        if top2_ratio >= 0.85:
            penalties.append(min(0.85, (top2_ratio - 0.85) * 3.0 + 0.55))
    if token_count >= 10 and token_ratio >= 0.75 and top_token_len <= 3:
        penalties.append(min(0.85, (token_ratio - 0.75) * 2.0 + 0.55))
    if len(alnum) >= 12 and run3_ratio >= 0.20:
        penalties.append(min(0.85, (run3_ratio - 0.20) * 2.0 + 0.30))
    if len(alnum) >= 10:
        suffix_run = _max_run_len(alnum[-8:])
        if suffix_run >= 3:
            penalties.append(min(0.75, 0.25 + float(suffix_run - 2) * 0.20))

    score = 1.0
    for p in penalties:
        score *= float(max(0.0, 1.0 - float(p)))
    return float(np.clip(score, 0.0, 1.0))


def _filter_decoded_text(text: str, confidence: float) -> tuple[str, float]:
    score = _score_decoded_text(text)
    if score < 0.35:
        return "", 0.0
    return str(text), float(confidence) * float(score)


@dataclass
class MorseSymbol:
    """摩尔斯符号"""

    symbol: str  # "." 或 "-"
    start_time: float
    end_time: float
    duration: float
    confidence: float


@dataclass
class MorseCharacter:
    """摩尔斯字符"""

    character: str
    symbols: list[MorseSymbol]
    start_time: float
    end_time: float
    confidence: float


@dataclass(frozen=True, slots=True)
class MorseStreamResult:
    """流式解码输出"""

    text: str
    confidence: float
    characters: tuple[MorseCharacter, ...]


class MorseDecoder:
    """摩尔斯解码器"""

    # 标准摩尔斯电码表
    MORSE_CODE: dict[str, str] = {
        "A": ".-",
        "B": "-...",
        "C": "-.-.",
        "D": "-..",
        "E": ".",
        "F": "..-.",
        "G": "--.",
        "H": "....",
        "I": "..",
        "J": ".---",
        "K": "-.-",
        "L": ".-..",
        "M": "--",
        "N": "-.",
        "O": "---",
        "P": ".--.",
        "Q": "--.-",
        "R": ".-.",
        "S": "...",
        "T": "-",
        "U": "..-",
        "V": "...-",
        "W": ".--",
        "X": "-..-",
        "Y": "-.--",
        "Z": "--..",
        "0": "-----",
        "1": ".----",
        "2": "..---",
        "3": "...--",
        "4": "....-",
        "5": ".....",
        "6": "-....",
        "7": "--...",
        "8": "---..",
        "9": "----.",
        ".": ".-.-.-",
        ",": "--..--",
        "?": "..--..",
        "'": ".----.",
        "!": "-.-.--",
        "/": "-..-.",
        "(": "-.--.",
        ")": "-.--.-",
        "&": ".-...",
        ":": "---...",
        ";": "-.-.-.",
        "=": "-...-",
        "+": ".-.-.",
        "-": "-....-",
        "_": "..--.-",
        '"': ".-..-.",
        "$": "...-..-",
        "@": ".--.-.",
        " ": " ",  # 空格表示字符间隔
    }

    # 反向查找表
    REVERSE_MORSE: dict[str, str] = {v: k for k, v in MORSE_CODE.items()}

    def __init__(
        self,
        *,
        min_symbol_s: float | None = None,
    ) -> None:
        self.logger = get_logger("morse_decoder")
        self.config = load_config().morse_decoder

        # 状态变量
        self.sample_rate = self.config.sample_rate
        self.smoothing_window = self.config.smoothing_window
        self.min_symbol_s = float(min_symbol_s) if min_symbol_s is not None else None

        # 信号处理参数
        self.noise_floor = 0.01
        self.signal_threshold = 0.0
        self.adaptive_threshold = True

        # 解码状态
        self.current_symbols: list[MorseSymbol] = []
        self.current_character_symbols: list[MorseSymbol] = []
        self.last_signal_time = 0.0
        self.last_noise_time = 0.0
        self.is_in_signal = False

        # 统计信息
        self.dit_length_estimate = self.config.min_dit_length
        self.dah_length_estimate = self.dit_length_estimate * self.config.dit_dah_ratio
        self.symbol_gap_estimate = self.dit_length_estimate
        self.character_gap_estimate = self.dit_length_estimate * 3
        self.word_gap_estimate = self.dit_length_estimate * self.config.word_space_ratio

    def preprocess_audio(self, audio_data: np.ndarray) -> np.ndarray:
        """
        预处理音频数据

        Args:
            audio_data: 原始音频数据

        Returns:
            处理后的音频数据
        """
        # 转换为单声道（如果立体声）
        if len(audio_data.shape) > 1:
            audio_data = np.mean(audio_data, axis=1)

        # 归一化
        if np.max(np.abs(audio_data)) > 0:
            audio_data = audio_data / np.max(np.abs(audio_data))

        nyquist = self.sample_rate / 2
        low_hz = 300.0
        high_hz = 3000.0
        if audio_data.size >= int(0.15 * float(self.sample_rate)):
            n = int(audio_data.size)
            window = np.hanning(n).astype(np.float32, copy=False)
            spec = np.fft.rfft(audio_data.astype(np.float32, copy=False) * window)
            mag = np.abs(spec)
            freqs = np.fft.rfftfreq(n, d=1.0 / float(self.sample_rate))
            mask = (freqs >= 300.0) & (freqs <= 900.0)
            if np.any(mask):
                peak_i = int(np.argmax(mag[mask]))
                peak_freq = float(freqs[mask][peak_i])
                if 250.0 <= peak_freq <= 1000.0:
                    low_hz = max(200.0, peak_freq - 150.0)
                    high_hz = min(1200.0, peak_freq + 150.0)

        low = float(low_hz) / float(nyquist)
        high = float(high_hz) / float(nyquist)
        high = min(high, 0.98)
        low = max(low, 1e-4)
        if high <= low:
            low = 300.0 / float(nyquist)
            high = min(3000.0 / float(nyquist), 0.98)

        b, a = signal.butter(4, [low, high], btype="band")
        filtered = signal.filtfilt(b, a, audio_data.astype(np.float32, copy=False))

        # 包络检测
        envelope = np.abs(signal.hilbert(filtered))

        # 平滑
        if self.smoothing_window > 1:
            window = np.ones(self.smoothing_window) / self.smoothing_window
            envelope = np.convolve(envelope, window, mode="same")

        return envelope.astype(np.float32, copy=False)

    def _min_symbol_duration_s(self) -> float:
        base = float(self.config.min_dit_length) * 0.6
        if self.min_symbol_s is None:
            return base
        return max(base, float(self.min_symbol_s))

    def detect_signal(
        self, envelope: np.ndarray, time_offset: float = 0.0
    ) -> list[MorseSymbol]:
        """
        检测信号中的摩尔斯符号

        Args:
            envelope: 音频包络
            time_offset: 时间偏移量

        Returns:
            检测到的摩尔斯符号列表
        """
        symbols: list[MorseSymbol] = []
        if envelope.size == 0:
            return symbols

        if self.adaptive_threshold:
            noise = float(np.percentile(envelope, 20))
            hi = float(np.percentile(envelope, 95))
            dyn = max(1e-6, hi - noise)
            self.noise_floor = noise
            self.signal_threshold = noise + dyn * float(self.config.threshold_ratio)

        self.signal_threshold = max(
            float(self.signal_threshold),
            float(self.noise_floor) * 1.5,
        )
        low_threshold = (
            float(self.noise_floor)
            + (float(self.signal_threshold) - float(self.noise_floor)) * 0.5
        )

        signal_starts: list[int] = []
        signal_ends: list[int] = []
        in_signal = False
        start_idx = 0
        for i, v in enumerate(envelope.tolist()):
            if not in_signal:
                if float(v) >= float(self.signal_threshold):
                    in_signal = True
                    start_idx = int(i)
            else:
                if float(v) <= float(low_threshold):
                    in_signal = False
                    signal_starts.append(int(start_idx))
                    signal_ends.append(int(i))
        if in_signal:
            signal_starts.append(int(start_idx))
            signal_ends.append(int(envelope.size - 1))

        # 创建符号
        hi_ref = float(np.percentile(envelope, 95))
        contrast = max(1e-6, hi_ref - float(self.noise_floor))
        min_duration = self._min_symbol_duration_s()
        for start_idx, end_idx in zip(signal_starts, signal_ends, strict=True):
            duration = (int(end_idx) - int(start_idx)) / float(self.sample_rate)

            # 过滤太短的信号（可能是噪声）
            if duration < float(min_duration):
                continue

            # 确定符号类型（点或划）
            boundary = float(self.dit_length_estimate) * (
                0.5 * (1.0 + float(self.config.dit_dah_ratio))
            )
            if duration < boundary:
                symbol_type = "."
            else:
                symbol_type = "-"

            # 计算置信度
            seg = envelope[int(start_idx) : int(end_idx)]
            if seg.size == 0:
                continue
            signal_strength = float(np.mean(seg))
            confidence = (signal_strength - float(self.noise_floor)) / float(contrast)
            confidence = float(np.clip(confidence, 0.0, 1.0))

            # 创建符号
            symbol = MorseSymbol(
                symbol=symbol_type,
                start_time=time_offset + start_idx / self.sample_rate,
                end_time=time_offset + end_idx / self.sample_rate,
                duration=duration,
                confidence=confidence,
            )

            symbols.append(symbol)

            # 更新长度估计
            alpha = 0.05
            if symbol_type == ".":
                if (
                    float(self.config.min_dit_length)
                    <= duration
                    <= float(self.config.max_dit_length) * 1.3
                ):
                    dit = (1.0 - alpha) * float(
                        self.dit_length_estimate
                    ) + alpha * float(duration)
                    self.dit_length_estimate = float(
                        np.clip(
                            dit,
                            float(self.config.min_dit_length),
                            float(self.config.max_dit_length),
                        )
                    )
            else:
                max_dah = float(self.config.max_dit_length) * float(
                    self.config.dit_dah_ratio
                )
                if (
                    float(self.config.min_dit_length) * 1.5
                    <= duration
                    <= float(max_dah) * 1.6
                ):
                    dit_from_dah = float(duration) / float(self.config.dit_dah_ratio)
                    dit = (1.0 - alpha) * float(
                        self.dit_length_estimate
                    ) + alpha * float(dit_from_dah)
                    self.dit_length_estimate = float(
                        np.clip(
                            dit,
                            float(self.config.min_dit_length),
                            float(self.config.max_dit_length),
                        )
                    )

            self.dah_length_estimate = float(self.dit_length_estimate) * float(
                self.config.dit_dah_ratio
            )
            self.symbol_gap_estimate = float(self.dit_length_estimate)
            self.character_gap_estimate = float(self.dit_length_estimate) * 3.0
            self.word_gap_estimate = float(self.dit_length_estimate) * float(
                self.config.word_space_ratio
            )

        return symbols

    def symbols_to_characters(self, symbols: list[MorseSymbol]) -> list[MorseCharacter]:
        """
        将符号序列转换为字符

        Args:
            symbols: 摩尔斯符号列表

        Returns:
            摩尔斯字符列表
        """
        characters: list[MorseCharacter] = []
        current_symbols: list[MorseSymbol] = []

        if not symbols:
            return characters

        # 按时间排序
        sorted_symbols = sorted(symbols, key=lambda s: s.start_time)

        for i, symbol in enumerate(sorted_symbols):
            current_symbols.append(symbol)

            # 检查是否是字符结束
            is_last_symbol = i == len(sorted_symbols) - 1
            next_symbol_gap = float("inf")

            if not is_last_symbol:
                next_symbol = sorted_symbols[i + 1]
                next_symbol_gap = next_symbol.start_time - symbol.end_time

            # 如果间隔大于字符间隔阈值，或者这是最后一个符号
            char_gap_threshold = self.character_gap_estimate * 0.7
            if next_symbol_gap > char_gap_threshold or is_last_symbol:
                # 将当前符号序列转换为字符
                if current_symbols:
                    character = self._create_character(current_symbols)
                    if character:
                        characters.append(character)

                    # 重置当前符号序列
                    current_symbols = []

        return characters

    def _create_character(self, symbols: list[MorseSymbol]) -> MorseCharacter | None:
        """从符号序列创建字符"""
        if not symbols:
            return None

        if len(symbols) > 6:
            confidence = float(np.mean([s.confidence for s in symbols])) * 0.1
            return MorseCharacter(
                character="?",
                symbols=symbols,
                start_time=symbols[0].start_time,
                end_time=symbols[-1].end_time,
                confidence=float(confidence),
            )

        # 构建摩尔斯模式
        pattern = "".join(s.symbol for s in symbols)

        # 查找对应的字符
        character = self.REVERSE_MORSE.get(pattern)
        used_fuzzy = False

        if character is None:
            # 尝试模糊匹配
            character = self._fuzzy_match(pattern)
            used_fuzzy = character is not None

        # 计算整体置信度
        confidence = float(np.mean([s.confidence for s in symbols]))
        if character is None:
            confidence *= 0.15
        elif used_fuzzy:
            confidence *= 0.55

        # 创建字符对象
        return MorseCharacter(
            character=character if character else "?",
            symbols=symbols,
            start_time=symbols[0].start_time,
            end_time=symbols[-1].end_time,
            confidence=float(confidence),
        )

    def _fuzzy_match(self, pattern: str) -> str | None:
        """模糊匹配摩尔斯模式"""
        if not pattern:
            return None

        # 简单的模糊匹配：允许一个符号的错误
        for code_pattern, char in self.REVERSE_MORSE.items():
            if code_pattern == " ":  # 跳过空格
                continue

            # 计算编辑距离（简单版）
            if len(pattern) == len(code_pattern):
                diff_count = sum(
                    1 for a, b in zip(pattern, code_pattern, strict=True) if a != b
                )
                if diff_count <= 1:
                    return char

        return None

    def characters_to_text(self, characters: list[MorseCharacter]) -> tuple[str, float]:
        """
        将字符列表转换为文本

        Args:
            characters: 摩尔斯字符列表

        Returns:
            (文本, 平均置信度)
        """
        if not characters:
            return "", 0.0

        text_parts = []
        confidences = []

        for i, char in enumerate(characters):
            text_parts.append(char.character)
            confidences.append(char.confidence)

            # 检查是否需要添加空格
            if i < len(characters) - 1:
                next_char = characters[i + 1]
                gap = next_char.start_time - char.end_time

                if gap > self.word_gap_estimate * 0.7:
                    text_parts.append(" ")

        text = "".join(text_parts).strip()
        avg_confidence = np.mean(confidences) if confidences else 0.0

        return text, avg_confidence

    def decode(
        self, audio_data: np.ndarray, time_offset: float = 0.0
    ) -> tuple[str, float]:
        """
        解码音频数据中的摩尔斯电码

        Args:
            audio_data: 音频数据
            time_offset: 时间偏移量

        Returns:
            (解码文本, 置信度)
        """
        try:
            # 预处理音频
            envelope = self.preprocess_audio(audio_data)

            # 检测符号
            symbols = self.detect_signal(envelope, time_offset)

            # 将符号转换为字符
            characters = self.symbols_to_characters(symbols)

            # 将字符转换为文本
            text, confidence = self.characters_to_text(characters)
            text, confidence = _filter_decoded_text(text, confidence)

            # 记录解码结果
            if text:
                self.logger.debug(f"解码结果: '{text}' (置信度: {confidence:.2f})")

            return text, confidence

        except Exception as e:
            self.logger.error(f"解码过程中出错: {e}")
            return "", 0.0

    def reset(self) -> None:
        """重置解码器状态"""
        self.current_symbols = []
        self.current_character_symbols = []
        self.last_signal_time = 0.0
        self.last_noise_time = 0.0
        self.is_in_signal = False

        # 重置长度估计
        self.dit_length_estimate = self.config.min_dit_length
        self.dah_length_estimate = self.dit_length_estimate * self.config.dit_dah_ratio
        self.symbol_gap_estimate = self.dit_length_estimate
        self.character_gap_estimate = self.dit_length_estimate * 3
        self.word_gap_estimate = self.dit_length_estimate * self.config.word_space_ratio


class MorseStreamDecoder:
    """摩尔斯流式解码器（面向实时音频块）。"""

    def __init__(
        self,
        decoder: MorseDecoder | None = None,
        *,
        analysis_window_s: float = 1.2,
        max_buffer_s: float = 4.0,
        stable_delay_s: float = 0.2,
    ) -> None:
        self.decoder = decoder or MorseDecoder()
        self.sample_rate = int(self.decoder.sample_rate)
        self.analysis_window_s = float(analysis_window_s)
        self.max_buffer_s = float(max_buffer_s)
        self.stable_delay_s = float(stable_delay_s)

        self._buffer = np.zeros(0, dtype=np.float32)
        self._total_samples = 0
        self._last_emitted_end_time = float("-inf")
        self._last_emitted_char: MorseCharacter | None = None
        self._recent_text = ""

    def reset(self) -> None:
        self.decoder.reset()
        self._buffer = np.zeros(0, dtype=np.float32)
        self._total_samples = 0
        self._last_emitted_end_time = float("-inf")
        self._last_emitted_char = None
        self._recent_text = ""

    def feed(self, audio_chunk: np.ndarray) -> MorseStreamResult:
        """
        输入一段音频并返回可稳定输出的新字符。

        Args:
            audio_chunk: 单声道 float32 音频块，范围建议 [-1, 1]

        Returns:
            新增文本、置信度与字符列表
        """
        if audio_chunk.size == 0:
            return MorseStreamResult(text="", confidence=0.0, characters=())

        chunk = audio_chunk
        if len(chunk.shape) > 1:
            chunk = np.mean(chunk, axis=1)
        chunk = chunk.astype(np.float32, copy=False)

        if self._buffer.size == 0:
            self._buffer = chunk
        else:
            self._buffer = np.concatenate([self._buffer, chunk]).astype(
                np.float32,
                copy=False,
            )

        self._total_samples += int(chunk.size)

        max_keep = int(round(self.max_buffer_s * self.sample_rate))
        if max_keep > 0 and self._buffer.size > max_keep:
            self._buffer = self._buffer[-max_keep:]

        window_n = int(round(self.analysis_window_s * self.sample_rate))
        if window_n <= 0 or self._buffer.size < window_n:
            return MorseStreamResult(text="", confidence=0.0, characters=())

        current_time = float(self._total_samples) / float(self.sample_rate)
        window_start_time = current_time - float(window_n) / float(self.sample_rate)
        window_samples = self._buffer[-window_n:]

        envelope = self.decoder.preprocess_audio(window_samples)
        symbols = self.decoder.detect_signal(envelope, time_offset=window_start_time)
        characters = self.decoder.symbols_to_characters(symbols)

        stable_cutoff = current_time - float(self.stable_delay_s)
        stable_chars = [c for c in characters if c.end_time <= stable_cutoff]
        new_chars = [
            c for c in stable_chars if c.end_time > self._last_emitted_end_time + 1e-6
        ]

        if not new_chars:
            return MorseStreamResult(text="", confidence=0.0, characters=())

        text = self._characters_to_incremental_text(new_chars)
        confidence = float(np.mean([c.confidence for c in new_chars]))

        self._last_emitted_end_time = float(new_chars[-1].end_time)
        self._last_emitted_char = new_chars[-1]

        recent = (self._recent_text + text)[-160:]
        score = _score_decoded_text(recent)
        self._recent_text = recent
        if score < 0.2:
            self._recent_text = ""
        if score < 0.35:
            return MorseStreamResult(text="", confidence=0.0, characters=())
        return MorseStreamResult(
            text=text,
            confidence=float(confidence) * float(score),
            characters=tuple(new_chars),
        )

    def _characters_to_incremental_text(self, new_chars: list[MorseCharacter]) -> str:
        parts: list[str] = []

        if self._last_emitted_char is not None:
            gap = float(new_chars[0].start_time - self._last_emitted_char.end_time)
            if gap > self.decoder.word_gap_estimate * 0.7:
                parts.append(" ")

        for i, char in enumerate(new_chars):
            parts.append(char.character)
            if i < len(new_chars) - 1:
                gap = float(new_chars[i + 1].start_time - char.end_time)
                if gap > self.decoder.word_gap_estimate * 0.7:
                    parts.append(" ")

        return "".join(parts)
