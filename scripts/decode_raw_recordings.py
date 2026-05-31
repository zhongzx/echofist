from __future__ import annotations

import argparse
import re
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from echofist.core import gg_decode_mono


@dataclass(frozen=True)
class RecordingInfo:
    path: Path
    seconds: float
    timestamp: str
    server: str


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="decode_raw_recordings.py")
    p.add_argument("--dir", type=Path, default=Path("recordings"))
    p.add_argument("--min-seconds", type=float, default=20.0)
    p.add_argument(
        "--exclude",
        type=str,
        default="hotlisten_20260530T170045Z_db0ovp.de_8073_14p016400MHz_spots.wav",
    )
    p.add_argument("--wpm-min", type=int, default=12)
    p.add_argument("--wpm-max", type=int, default=40)
    p.add_argument("--coarse-wpm-step", type=int, default=5)
    p.add_argument("--min-on-dits", type=float, default=0.4)
    p.add_argument("--min-off-dits", type=float, default=0.25)
    p.add_argument("--max-on-dits", type=float, default=12.0)
    p.add_argument("--update-cost-gate", type=float, default=1.0)
    p.add_argument("--emit-cost-gate", type=float, default=0.35)
    p.add_argument("--wpm-smooth-alpha", type=float, default=0.2)
    return p.parse_args(argv)


def _wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
    if sr <= 0:
        return 0.0
    return n / float(sr)


def _parse_info(path: Path, seconds: float) -> RecordingInfo:
    pat = re.compile(r"^hotlisten_(\d{8}T\d{6}Z)_([^_]+)_\d+_.*_spots\.wav$")
    m = pat.match(path.name)
    if m is None:
        return RecordingInfo(
            path=path,
            seconds=seconds,
            timestamp=path.stem,
            server="unknown",
        )
    return RecordingInfo(
        path=path,
        seconds=seconds,
        timestamp=m.group(1),
        server=m.group(2),
    )


def list_recordings(
    directory: Path,
    min_seconds: float,
    exclude: str,
) -> list[RecordingInfo]:
    items: list[RecordingInfo] = []
    for p in sorted(directory.glob("*.wav")):
        if p.name == exclude:
            continue
        try:
            sec = _wav_seconds(p)
        except Exception:
            continue
        if sec < min_seconds:
            continue
        items.append(_parse_info(p, sec))
    return items


def main(argv: list[str]) -> int:
    args = _parse_args(argv)
    directory = Path(args.dir)
    if not directory.exists():
        return 0

    items = list_recordings(
        directory=directory,
        min_seconds=float(args.min_seconds),
        exclude=str(args.exclude),
    )

    for info in items:
        with wave.open(str(info.path), "rb") as wf:
            sr = int(wf.getframerate())
            ch = int(wf.getnchannels())
            sw = int(wf.getsampwidth())
            n = int(wf.getnframes())
            raw = wf.readframes(n)
        if sr <= 0 or sw != 2:
            continue
        x = np.frombuffer(raw, dtype=np.int16)
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
        samples = (x.astype(np.float32) / 32768.0).astype(np.float32, copy=False)
        res = gg_decode_mono(
            samples,
            sample_rate=sr,
            history_s=3.0,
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
        text = " ".join(str(res.text).split())
        print(f"{info.timestamp}｜{info.server}｜{text}")

    print(f"count={len(items)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
