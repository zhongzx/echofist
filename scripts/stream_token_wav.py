from __future__ import annotations

import argparse
import json
import sys
import time

from echofist.core.audio_io import read_wav_pcm16_mono
from echofist.core.morse_decoder import GgMorseStreamDecoder, gg_decode_mono
from echofist.core.token_extractor import TokenExtractor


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
    p = argparse.ArgumentParser(prog="stream_token_wav")
    p.add_argument("--wav", required=True)
    p.add_argument("--start-s", type=float, default=0.0)
    p.add_argument("--duration-s", type=float, default=None)
    p.add_argument("--warmup-s", type=float, default=2.0)
    p.add_argument("--tail-s", type=float, default=1.0)
    p.add_argument("--chunk-ms", type=float, default=40.0)
    p.add_argument("--decode-max-cost", type=float, default=0.45)
    p.add_argument("--decode-freq-hz", type=float, default=None)
    p.add_argument("--decode-wpm", type=float, default=None)
    p.add_argument("--decode-freq-min-hz", type=float, default=200.0)
    p.add_argument("--decode-freq-max-hz", type=float, default=1200.0)
    p.add_argument("--calibrate", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--calibrate-seconds", type=float, default=12.0)
    p.add_argument("--rx-window-chars", type=int, default=96)
    p.add_argument("--emit-step-chars", type=int, default=16)
    p.add_argument("--stable-emits", type=int, default=2)
    p.add_argument("--boundary-guard-chars", type=int, default=3)
    p.add_argument("--realtime", action=argparse.BooleanOptionalAction, default=False)
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--gate-output", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--show-rx", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--show-tokens", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--show-qso", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument(
        "--final-json",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    return p


def _calibrate_lock(
    *,
    samples,
    sample_rate: int,
    locked_pitch_hz: float,
    locked_wpm: float,
    calibrate: bool,
    calibrate_seconds: float,
    decode_max_cost: float,
    decode_freq_min_hz: float,
    decode_freq_max_hz: float,
) -> tuple[float, float]:
    if not calibrate:
        return locked_pitch_hz, locked_wpm
    if locked_pitch_hz > 0.0 and locked_wpm > 0.0:
        return locked_pitch_hz, locked_wpm

    sr_i = int(sample_rate)
    cal_s = max(1.0, float(calibrate_seconds))
    cal_n = int(round(cal_s * float(sr_i)))
    cal_n = max(1, min(int(samples.size), int(cal_n)))
    cal_x = samples[:cal_n]
    cal = gg_decode_mono(
        cal_x,
        sample_rate=int(sr_i),
        history_s=3.0,
        freq_min_hz=float(decode_freq_min_hz),
        freq_max_hz=float(decode_freq_max_hz),
        wpm_min=12,
        wpm_max=40,
        coarse_wpm_step=5,
        min_on_dits=0.4,
        min_off_dits=0.25,
        update_cost_gate=1.0,
        emit_cost_gate=float(decode_max_cost),
        full_search_period_frames=4,
        tracking_level_delta=10,
    )
    if locked_pitch_hz <= 0.0 and float(cal.pitch_hz) > 0.0:
        locked_pitch_hz = float(cal.pitch_hz)
    if locked_wpm <= 0.0 and float(cal.speed_wpm) > 0.0:
        locked_wpm = float(cal.speed_wpm)
    return locked_pitch_hz, locked_wpm


def _build_stream_decoder(
    *,
    sample_rate: int,
    locked_pitch_hz: float,
    locked_wpm: float,
    decode_max_cost: float,
    decode_freq_min_hz: float,
    decode_freq_max_hz: float,
) -> GgMorseStreamDecoder:
    sr_i = int(sample_rate)
    return GgMorseStreamDecoder(
        sample_rate_in=sr_i,
        history_s=3.0,
        frequency_hz=float(locked_pitch_hz),
        speed_wpm=float(locked_wpm),
        freq_min_hz=float(decode_freq_min_hz),
        freq_max_hz=float(decode_freq_max_hz),
        wpm_min=12,
        wpm_max=40,
        coarse_wpm_step=5,
        min_on_dits=0.4,
        min_off_dits=0.25,
        emit_cost_gate=float(decode_max_cost),
        full_search_period_frames=4,
        tracking_level_delta=10,
    )


def _maybe_sleep_realtime(
    *,
    realtime: bool,
    started_at: float,
    fed_s: float,
    speed: float,
) -> None:
    if not realtime:
        return
    if float(speed) <= 0.0:
        return
    target = started_at + float(fed_s) / float(speed)
    delay = target - time.monotonic()
    if delay > 0:
        time.sleep(min(0.25, float(delay)))


def _emit_and_process(
    *,
    line: str,
    time_s: float,
    semantic: TokenExtractor,
    qsos: list[dict[str, str]],
    gate_output: bool,
    output_start_s: float,
    output_end_s: float | None,
    show_rx: bool,
    show_tokens: bool,
    show_qso: bool,
) -> None:
    in_window = True
    if gate_output:
        if float(time_s) < float(output_start_s):
            in_window = False
        if output_end_s is not None and float(time_s) > float(output_end_s):
            in_window = False

    if show_rx and in_window:
        print(line, file=sys.stderr, flush=True)
    events = semantic.feed(line)
    for ev in events:
        if ev.kind == "TOKENS":
            if show_tokens and in_window:
                print(
                    json.dumps(
                        {
                            "type": ev.kind,
                            "t_s": ev.t_s,
                            "emit": ev.emit,
                            "offset_end": ev.offset_end,
                            "tokens": ev.tokens,
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            continue
        if ev.kind == "QSO_LOG":
            if in_window:
                qsos.append(ev.qso)
            if show_qso and in_window:
                print(
                    json.dumps(
                        {
                            "type": ev.kind,
                            "t_s": ev.t_s,
                            "emit": ev.emit,
                            "offset_end": ev.offset_end,
                            "qso": ev.qso,
                        },
                        indent=2,
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            continue
        if show_qso and in_window:
            print(
                json.dumps(
                    {
                        "type": ev.kind,
                        "t_s": ev.t_s,
                        "emit": ev.emit,
                        "offset_end": ev.offset_end,
                        "callsign": ev.callsign,
                        "entity": ev.entity,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                flush=True,
            )


def _emit_sliding_window(
    *,
    stream: str,
    window_chars: int,
    offset_end: int,
    emit: int,
    time_s: float,
    semantic: TokenExtractor,
    qsos: list[dict[str, str]],
    gate_output: bool,
    output_start_s: float,
    output_end_s: float | None,
    show_rx: bool,
    show_tokens: bool,
    show_qso: bool,
) -> None:
    k = max(1, int(window_chars))
    off = max(0, int(offset_end))
    rx = stream[max(0, off - k) : off]
    line = f"{float(time_s):7.1f}s emit={int(emit)} offset_end={off} rx={rx!r}"
    _emit_and_process(
        line=line,
        time_s=float(time_s),
        semantic=semantic,
        qsos=qsos,
        gate_output=bool(gate_output),
        output_start_s=float(output_start_s),
        output_end_s=output_end_s,
        show_rx=show_rx,
        show_tokens=show_tokens,
        show_qso=show_qso,
    )


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    sr, samples = read_wav_pcm16_mono(args.wav)
    sr_i = int(sr)
    if sr_i <= 0:
        raise ValueError(f"invalid sample rate: {sr}")

    chunk_n = int(round(float(args.chunk_ms) / 1000.0 * float(sr_i)))
    chunk_n = max(1, int(chunk_n))

    total_s = float(samples.size) / float(sr_i)
    start_s = max(0.0, float(args.start_s))
    duration_s: float | None
    if args.duration_s is None:
        duration_s = None
    else:
        duration_s = max(0.0, float(args.duration_s))
    output_start_s = start_s
    output_end_s: float | None
    if duration_s is None:
        output_end_s = None
    else:
        output_end_s = min(float(total_s), float(start_s + duration_s))

    warmup_s = max(0.0, float(args.warmup_s))
    tail_s = max(0.0, float(args.tail_s))
    feed_start_s = max(0.0, float(output_start_s - warmup_s))
    feed_end_s: float
    if output_end_s is None:
        feed_end_s = min(float(total_s), float(total_s))
    else:
        feed_end_s = min(float(total_s), float(output_end_s + tail_s))

    feed_start_i = int(round(feed_start_s * float(sr_i)))
    feed_end_i = int(round(feed_end_s * float(sr_i)))
    feed_start_i = max(0, min(feed_start_i, int(samples.size)))
    feed_end_i = max(feed_start_i, min(feed_end_i, int(samples.size)))

    locked_pitch_hz = float(args.decode_freq_hz) if args.decode_freq_hz else -1.0
    locked_wpm = float(args.decode_wpm) if args.decode_wpm else -1.0

    locked_pitch_hz, locked_wpm = _calibrate_lock(
        samples=samples[feed_start_i:feed_end_i],
        sample_rate=sr_i,
        locked_pitch_hz=locked_pitch_hz,
        locked_wpm=locked_wpm,
        calibrate=bool(args.calibrate),
        calibrate_seconds=float(args.calibrate_seconds),
        decode_max_cost=float(args.decode_max_cost),
        decode_freq_min_hz=float(args.decode_freq_min_hz),
        decode_freq_max_hz=float(args.decode_freq_max_hz),
    )
    decoder = _build_stream_decoder(
        sample_rate=sr_i,
        locked_pitch_hz=locked_pitch_hz,
        locked_wpm=locked_wpm,
        decode_max_cost=float(args.decode_max_cost),
        decode_freq_min_hz=float(args.decode_freq_min_hz),
        decode_freq_max_hz=float(args.decode_freq_max_hz),
    )

    semantic = TokenExtractor(
        rx_window_chars=int(args.rx_window_chars),
        stable_emits=int(args.stable_emits),
        boundary_guard_chars=int(args.boundary_guard_chars),
    )
    qsos: list[dict[str, str]] = []
    stream = ""
    emit = 0
    last_emitted_offset = 0
    step = max(1, int(args.emit_step_chars))
    k = max(1, int(args.rx_window_chars))

    started_at = time.monotonic()
    fed_s = 0.0
    abs_fed_s = float(feed_start_s)
    for i in range(int(feed_start_i), int(feed_end_i), int(chunk_n)):
        _maybe_sleep_realtime(
            realtime=bool(args.realtime),
            started_at=started_at,
            fed_s=fed_s,
            speed=float(args.speed),
        )

        chunk = samples[i : min(int(feed_end_i), i + int(chunk_n))]
        if chunk.size == 0:
            break
        fed_s += float(chunk.size) / float(sr_i)
        abs_fed_s = float(feed_start_s) + float(fed_s)

        res = decoder.feed(chunk)
        text = _normalize_piece(str(res.text))
        if not text:
            continue

        stream += text
        t_s = float(i) / float(sr_i)
        while last_emitted_offset + step <= len(stream):
            last_emitted_offset += step
            emit += 1
            _emit_sliding_window(
                stream=stream,
                window_chars=k,
                offset_end=last_emitted_offset,
                emit=emit,
                time_s=t_s,
                semantic=semantic,
                qsos=qsos,
                gate_output=bool(args.gate_output),
                output_start_s=float(output_start_s),
                output_end_s=output_end_s,
                show_rx=bool(args.show_rx),
                show_tokens=bool(args.show_tokens),
                show_qso=bool(args.show_qso),
            )

    tail = decoder.flush(tail_s=0.6)
    tail_text = _normalize_piece(str(tail.text))
    if tail_text:
        stream += tail_text
        while last_emitted_offset + step <= len(stream):
            last_emitted_offset += step
            emit += 1
            _emit_sliding_window(
                stream=stream,
                window_chars=k,
                offset_end=last_emitted_offset,
                emit=emit,
                time_s=abs_fed_s,
                semantic=semantic,
                qsos=qsos,
                gate_output=bool(args.gate_output),
                output_start_s=float(output_start_s),
                output_end_s=output_end_s,
                show_rx=bool(args.show_rx),
                show_tokens=bool(args.show_tokens),
                show_qso=bool(args.show_qso),
            )

    if last_emitted_offset < len(stream):
        last_emitted_offset = len(stream)
        emit += 1
        _emit_sliding_window(
            stream=stream,
            window_chars=k,
            offset_end=last_emitted_offset,
            emit=emit,
            time_s=abs_fed_s,
            semantic=semantic,
            qsos=qsos,
            gate_output=bool(args.gate_output),
            output_start_s=float(output_start_s),
            output_end_s=output_end_s,
            show_rx=bool(args.show_rx),
            show_tokens=bool(args.show_tokens),
            show_qso=bool(args.show_qso),
        )

    if bool(args.final_json):
        print(json.dumps(qsos, indent=2, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
