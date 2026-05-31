from __future__ import annotations

import argparse
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from echofist.core.morse_decoder import gg_decode_mono


@dataclass(frozen=True, slots=True)
class PerfRow:
    name: str
    audio_s: float
    wall_s: float
    cost: float
    text_len: int


def _wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
    return (n / float(sr)) if sr else 0.0


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="perf_gg_static.py")
    p.add_argument("--dir", type=Path, default=Path("recordings"))
    p.add_argument("--min-seconds", type=float, default=20.0)
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--n-files", type=int, default=5)
    p.add_argument(
        "--single-file",
        type=Path,
        default=Path(
            "recordings/"
            "hotlisten_20260530T170045Z_db0ovp.de_8073_14p016400MHz_spots.wav"
        ),
    )

    p.add_argument("--history-s", type=float, default=3.0)
    p.add_argument("--wpm-min", type=int, default=12)
    p.add_argument("--wpm-max", type=int, default=40)
    p.add_argument("--coarse-wpm-step", type=int, default=5)
    p.add_argument("--min-on-dits", type=float, default=0.4)
    p.add_argument("--min-off-dits", type=float, default=0.25)
    p.add_argument("--emit-cost-gate", type=float, default=0.35)
    return p.parse_args(argv)


def decode_one(path: Path, args: argparse.Namespace) -> PerfRow:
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
    x_i16 = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        x_i16 = x_i16.reshape(-1, ch).mean(axis=1)
    x = (x_i16.astype(np.float32) / 32768.0).astype(np.float32, copy=False)
    audio_s = float(x.size) / float(sr)
    t0 = time.perf_counter()
    res = gg_decode_mono(
        x,
        sample_rate=int(sr),
        history_s=float(args.history_s),
        wpm_min=int(args.wpm_min),
        wpm_max=int(args.wpm_max),
        coarse_wpm_step=int(args.coarse_wpm_step),
        min_on_dits=float(args.min_on_dits),
        min_off_dits=float(args.min_off_dits),
        emit_cost_gate=float(args.emit_cost_gate),
    )
    wall_s = time.perf_counter() - t0
    return PerfRow(
        name=path.name,
        audio_s=float(audio_s),
        wall_s=float(wall_s),
        cost=float(res.cost),
        text_len=int(len(res.text)),
    )


def select_files(directory: Path, min_seconds: float, n_files: int) -> list[Path]:
    items: list[tuple[float, Path]] = []
    for p in sorted(directory.glob("*.wav")):
        try:
            sec = _wav_seconds(p)
        except Exception:
            continue
        if float(sec) >= float(min_seconds):
            items.append((float(sec), p))
    items.sort(key=lambda t: t[0], reverse=True)
    return [p for _sec, p in items[: int(max(1, n_files))]]


def main(argv: list[str]) -> int:
    args = _parse_args(argv)
    directory = Path(args.dir)
    if not directory.exists():
        return 0

    single = Path(args.single_file)
    if single.exists():
        row = decode_one(single, args=args)
        rtf = row.wall_s / row.audio_s if row.audio_s > 0 else 0.0
        print("single:")
        print(
            f"{row.name} audio_s={row.audio_s:.2f} wall_s={row.wall_s:.3f} "
            f"RTF={rtf:.3f} cost={row.cost:.4f} text_len={row.text_len}"
        )
    else:
        print(f"single: SKIP missing file: {single}")

    sel = select_files(
        directory=directory,
        min_seconds=float(args.min_seconds),
        n_files=int(args.n_files),
    )
    if not sel:
        return 0

    print("multi:")
    print("selected_files:")
    for p in sel:
        print(f" - {p.name}")

    from concurrent.futures import ProcessPoolExecutor, as_completed

    t0 = time.perf_counter()
    rows: list[PerfRow] = []
    with ProcessPoolExecutor(max_workers=int(args.workers)) as ex:
        futs = [ex.submit(decode_one, p, args) for p in sel]
        for fut in as_completed(futs):
            rows.append(fut.result())
    wall = time.perf_counter() - t0

    rows.sort(key=lambda r: r.name)
    sum_audio = float(sum(r.audio_s for r in rows))
    throughput = (sum_audio / wall) if wall > 0 else 0.0
    print("per_file_results:")
    for r in rows:
        rtf = r.wall_s / r.audio_s if r.audio_s > 0 else 0.0
        print(
            f"{r.name} audio_s={r.audio_s:.2f} wall_s={r.wall_s:.3f} "
            f"RTF={rtf:.3f} cost={r.cost:.4f} text_len={r.text_len}"
        )
    print("summary:")
    print(
        f"files={len(rows)} sum_audio_s={sum_audio:.2f} wall_s={wall:.3f} "
        f"throughput={throughput:.2f}x"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
