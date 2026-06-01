from __future__ import annotations

import argparse
import json
import sys
import time

from echofist.core.audio_io import read_wav_pcm16_mono
from echofist.core.morse_decoder import GgMorseStreamDecoder, gg_decode_mono
from echofist.core.semantic_processor import SemanticStreamProcessor


def _normalize_piece(raw: str) -> str:
    s = str(raw).replace("\n", " ").replace("\r", " ").replace("\t", " ")
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.?$* ")
    out: list[str] = []
    prev_space = False
    for ch in s:
        if ch == " ":
            if prev_space:
                continue
            out.append(" ")
            prev_space = True
            continue
        prev_space = False
        if "a" <= ch <= "z":
            ch = ch.upper()
        if ch in allowed:
            out.append(ch)
            continue
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            out.append(ch)
            continue
        out.append("?")
    return "".join(out)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="stream_semantic_wav")
    p.add_argument("--wav", required=True)
    p.add_argument("--chunk-ms", type=float, default=40.0)
    p.add_argument("--decode-max-cost", type=float, default=0.45)
    p.add_argument("--decode-freq-hz", type=float, default=None)
    p.add_argument("--decode-wpm", type=float, default=None)
    p.add_argument("--decode-freq-min-hz", type=float, default=200.0)
    p.add_argument("--decode-freq-max-hz", type=float, default=1200.0)
    p.add_argument("--calibrate", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--calibrate-seconds", type=float, default=12.0)
    p.add_argument("--keep-last-lines", type=int, default=8)
    p.add_argument("--realtime", action=argparse.BooleanOptionalAction, default=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    sr, samples = read_wav_pcm16_mono(args.wav)
    sr_i = int(sr)
    if sr_i <= 0:
        raise ValueError(f"invalid sample rate: {sr}")

    chunk_n = int(round(float(args.chunk_ms) / 1000.0 * float(sr_i)))
    chunk_n = max(1, int(chunk_n))
    chunk_s = float(chunk_n) / float(sr_i)

    locked_pitch_hz = float(args.decode_freq_hz) if args.decode_freq_hz else -1.0
    locked_wpm = float(args.decode_wpm) if args.decode_wpm else -1.0

    if bool(args.calibrate) and (locked_pitch_hz <= 0.0 or locked_wpm <= 0.0):
        cal_s = max(1.0, float(args.calibrate_seconds))
        cal_n = int(round(cal_s * float(sr_i)))
        cal_n = max(1, min(int(samples.size), int(cal_n)))
        cal_x = samples[:cal_n]
        cal = gg_decode_mono(
            cal_x,
            sample_rate=int(sr_i),
            history_s=3.0,
            freq_min_hz=float(args.decode_freq_min_hz),
            freq_max_hz=float(args.decode_freq_max_hz),
            wpm_min=12,
            wpm_max=40,
            coarse_wpm_step=5,
            min_on_dits=0.4,
            min_off_dits=0.25,
            update_cost_gate=1.0,
            emit_cost_gate=float(args.decode_max_cost),
            full_search_period_frames=4,
            tracking_level_delta=10,
        )
        if locked_pitch_hz <= 0.0 and float(cal.pitch_hz) > 0.0:
            locked_pitch_hz = float(cal.pitch_hz)
        if locked_wpm <= 0.0 and float(cal.speed_wpm) > 0.0:
            locked_wpm = float(cal.speed_wpm)

    decoder = GgMorseStreamDecoder(
        sample_rate_in=sr_i,
        history_s=3.0,
        frequency_hz=float(locked_pitch_hz),
        speed_wpm=float(locked_wpm),
        freq_min_hz=float(args.decode_freq_min_hz),
        freq_max_hz=float(args.decode_freq_max_hz),
        wpm_min=12,
        wpm_max=40,
        coarse_wpm_step=5,
        min_on_dits=0.4,
        min_off_dits=0.25,
        emit_cost_gate=float(args.decode_max_cost),
        full_search_period_frames=4,
        tracking_level_delta=10,
    )

    semantic = SemanticStreamProcessor(keep_last_lines=int(args.keep_last_lines))
    qsos: list[dict[str, str]] = []
    window = ""
    emit_windows = 0

    started_at = time.monotonic()
    fed_s = 0.0
    for i in range(0, int(samples.size), int(chunk_n)):
        if bool(args.realtime):
            target = started_at + fed_s
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(min(0.25, float(delay)))

        chunk = samples[i : i + int(chunk_n)]
        if chunk.size == 0:
            break
        fed_s += chunk_s

        res = decoder.feed(chunk)
        text = _normalize_piece(str(res.text))
        if not text:
            continue

        window += text
        while len(window) >= 32:
            emit_windows += 1
            head = window[:32]
            t_s = float(i) / float(sr_i)
            line = f"{t_s:7.1f}s emit={emit_windows} rx={head!r}"
            events = semantic.feed(line)
            qsos.extend([ev.qso for ev in events])
            window = window[32:]

    tail = decoder.flush(tail_s=0.6)
    tail_text = _normalize_piece(str(tail.text))
    if tail_text:
        window += tail_text
        while len(window) >= 32:
            emit_windows += 1
            head = window[:32]
            line = f"{fed_s:7.1f}s emit={emit_windows} rx={head!r}"
            events = semantic.feed(line)
            qsos.extend([ev.qso for ev in events])
            window = window[32:]

    print(json.dumps(qsos, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
