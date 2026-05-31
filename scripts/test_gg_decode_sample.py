from __future__ import annotations

import argparse
import sys
import wave
from pathlib import Path

import numpy as np

from echofist.core import gg_decode_mono


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="test_gg_decode_sample.py")
    p.add_argument(
        "--file",
        type=Path,
        default=Path(
            "recordings/"
            "hotlisten_20260530T170045Z_db0ovp.de_8073_14p016400MHz_spots.wav"
        ),
    )
    p.add_argument("--history-s", type=float, default=3.0)
    p.add_argument("--max-cost", type=float, default=0.35)
    p.add_argument("--min-pitch", type=float, default=200.0)
    p.add_argument("--max-pitch", type=float, default=1200.0)
    p.add_argument("--wpm-min", type=int, default=10)
    p.add_argument("--wpm-max", type=int, default=45)
    p.add_argument("--coarse-wpm-step", type=int, default=5)
    p.add_argument("--min-on-dits", type=float, default=0.4)
    p.add_argument("--min-off-dits", type=float, default=0.25)
    p.add_argument("--max-on-dits", type=float, default=12.0)
    p.add_argument("--update-cost-gate", type=float, default=1.0)
    p.add_argument("--emit-cost-gate", type=float, default=0.35)
    p.add_argument("--wpm-smooth-alpha", type=float, default=0.2)
    p.add_argument(
        "--expect-text",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    return p.parse_args(argv)


def _read_wav_pcm16_mono(path: Path) -> tuple[int, np.ndarray]:
    with wave.open(str(path), "rb") as wf:
        sr = int(wf.getframerate())
        ch = int(wf.getnchannels())
        sw = int(wf.getsampwidth())
        n = int(wf.getnframes())
        raw = wf.readframes(n)
    if sr <= 0:
        raise ValueError(f"invalid sample rate: {sr}")
    if sw != 2:
        raise ValueError("only 16-bit PCM supported")
    x = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    y = (x.astype(np.float32) / 32768.0).astype(np.float32, copy=False)
    return sr, y


def main(argv: list[str]) -> int:
    args = _parse_args(argv)
    path = Path(args.file)
    if not path.exists():
        sys.stderr.write(f"SKIP: file not found: {path}\n")
        return 0
    sr, samples = _read_wav_pcm16_mono(path)
    x = np.asarray(samples, dtype=np.float32)
    res = gg_decode_mono(
        x,
        sample_rate=int(sr),
        history_s=float(args.history_s),
        freq_min_hz=float(args.min_pitch),
        freq_max_hz=float(args.max_pitch),
        wpm_min=int(args.wpm_min),
        wpm_max=int(args.wpm_max),
        coarse_wpm_step=int(args.coarse_wpm_step),
        min_on_dits=float(args.min_on_dits),
        min_off_dits=float(args.min_off_dits),
        max_on_dits=float(args.max_on_dits),
        update_cost_gate=float(args.update_cost_gate),
        emit_cost_gate=float(args.emit_cost_gate),
        wpm_smooth_alpha=float(args.wpm_smooth_alpha),
    )
    sys.stdout.write(
        "gg_decode_mono: "
        f"pitch={res.pitch_hz:.1f}Hz "
        f"wpm={res.speed_wpm:.1f} "
        f"cost={res.cost:.4f} "
        f"thr={res.signal_threshold:.3f} "
        f"text={res.text!r}\n"
    )
    if float(res.cost) > float(args.max_cost):
        sys.stderr.write(f"FAIL: cost too high: {res.cost:.4f} > {args.max_cost}\n")
        return 2
    if bool(args.expect_text) and not str(res.text).strip():
        sys.stderr.write("FAIL: empty text\n")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
