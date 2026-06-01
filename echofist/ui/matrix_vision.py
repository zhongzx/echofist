"""
矩阵雨风格的 TUI 视觉预览（仿真驱动）
"""

from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from rich.console import Console
from rich.live import Live
from rich.text import Text

from echofist.core.audio_io import AudioIOError, read_wav_pcm16_mono
from echofist.core.audio_playback import AudioPlayer
from echofist.core.morse_decoder import (
    GgMorseStreamDecoder,
    GgStreamResult,
    gg_decode_mono,
)

_NOISE_POOL = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.*$"
_ROTATE_POOL = ".*$"


@dataclass(frozen=True)
class RainCell:
    char: str
    energy: float
    kind: Literal["noise", "signal"]


@dataclass
class ColumnState:
    cells: deque[RainCell]
    carry: float
    speed_cps: float
    intensity: float
    mode: str
    stream: deque[str]
    stream_hold: float
    spin_phase: int
    visible: bool
    gap_hold: float


@dataclass
class Crystallization:
    text: str
    row: int
    col: int
    created_at: float
    hold_seconds: float
    dissolve_seconds: float
    fall_rows: int
    gold: bool

    def alive(self, now: float) -> bool:
        return now - self.created_at < (self.hold_seconds + self.dissolve_seconds)

    def age_ratio(self, now: float) -> float:
        age = max(0.0, now - self.created_at)
        total = max(1e-6, self.hold_seconds + self.dissolve_seconds)
        return min(1.0, age / total)

    def dissolve_ratio(self, now: float) -> float:
        age = max(0.0, now - self.created_at)
        if age <= self.hold_seconds:
            return 0.0
        return _clamp01((age - self.hold_seconds) / max(1e-6, self.dissolve_seconds))


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _hex_rgb(r: int, g: int, b: int) -> str:
    rr = max(0, min(255, r))
    gg = max(0, min(255, g))
    bb = max(0, min(255, b))
    return f"#{rr:02x}{gg:02x}{bb:02x}"


def _cell_style(cell: RainCell, base_intensity: float, row_ratio: float) -> str:
    if cell.char == " ":
        return "#000000 on #000000"

    e = _clamp01(cell.energy * (0.25 + 0.95 * base_intensity))
    rr = _clamp01(row_ratio)
    e *= 1.0 - 0.72 * (rr**2.25)
    e = _clamp01(e)

    if cell.kind == "signal":
        g = int(40 + 190 * (e**0.65))
        b = int(6 + 36 * (e**1.2))
    else:
        g = int(18 + 120 * (e**0.9))
        b = int(0 + 18 * (e**1.8))

    color = _hex_rgb(0, g, b)
    base = f"{color} on #000000"
    if e > 0.86 and cell.kind == "signal":
        return "bold " + base
    return base


def _noise_char(rng: random.Random) -> str:
    return _NOISE_POOL[rng.randrange(0, len(_NOISE_POOL))]


def _rand01(seed: int) -> float:
    x = seed & 0x7FFFFFFF
    x = (1103515245 * x + 12345) & 0x7FFFFFFF
    return float(x) / float(0x7FFFFFFF)


def _map_pitch_to_col(pitch_hz: float, columns_count: int) -> int:
    if columns_count <= 0:
        return 0
    hz = float(pitch_hz)
    if hz <= 0.0:
        return max(0, (columns_count - 1) // 2)
    lo = 200.0
    hi = 1200.0
    r = (hz - lo) / max(1e-6, hi - lo)
    idx = int(round(_clamp01(r) * float(columns_count - 1)))
    return max(0, min(columns_count - 1, idx))


def _speed_from_wpm(wpm: float) -> float:
    x = float(wpm)
    if x <= 0.0:
        return -1.0
    lo = 10.0
    hi = 40.0
    r = _clamp01((x - lo) / max(1e-6, hi - lo))
    return (8.0 + 24.0 * r) * 0.75


def _clean_decoded_text(text: str) -> str:
    return " ".join(str(text).split())


@dataclass
class AudioDrive:
    decoder: GgMorseStreamDecoder
    sample_rate: int
    samples: np.ndarray
    index: int
    chunk_n: int
    chunk_s: float
    fed_s: float
    last_crystal_at: float
    last_result: GgStreamResult | None
    last_text: str
    pending_text: str
    pending_started_at: float
    locked_pitch_hz: float
    locked_wpm: float
    calibration_summary: str
    emit_count: int
    last_emit_at: float
    ended: bool


def _init_audio_drive(
    *,
    wav: str,
    chunk_ms: float,
    decode_max_cost: float,
    decode_freq_hz: float | None,
    decode_wpm: float | None,
    decode_freq_min_hz: float,
    decode_freq_max_hz: float,
    calibrate: bool,
    calibrate_seconds: float,
) -> AudioDrive:
    try:
        sr, samples = read_wav_pcm16_mono(Path(wav))
    except AudioIOError as e:
        raise ValueError(str(e)) from e

    sr_i = int(sr)
    if sr_i <= 0:
        raise ValueError(f"invalid sample rate: {sr}")

    chunk_n = int(round(float(chunk_ms) / 1000.0 * float(sr_i)))
    chunk_n = max(1, int(chunk_n))
    chunk_s = float(chunk_n) / float(sr_i)

    locked_pitch_hz = float(decode_freq_hz) if decode_freq_hz is not None else -1.0
    locked_wpm = float(decode_wpm) if decode_wpm is not None else -1.0
    calibration_summary = ""

    if bool(calibrate) and (locked_pitch_hz <= 0.0 or locked_wpm <= 0.0):
        cal_s = max(1.0, float(calibrate_seconds))
        cal_n = int(round(cal_s * float(sr_i)))
        cal_n = max(1, min(int(samples.size), int(cal_n)))
        cal_x = np.asarray(samples[:cal_n], dtype=np.float32)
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
        cal_text = _clean_decoded_text(cal.text)
        calibration_summary = (
            f"cal pitch={cal.pitch_hz:.0f}Hz wpm={cal.speed_wpm:.0f} "
            f"cost={cal.cost:.2f} text={cal_text[:10]!r}"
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
    return AudioDrive(
        decoder=decoder,
        sample_rate=sr_i,
        samples=np.asarray(samples, dtype=np.float32),
        index=0,
        chunk_n=chunk_n,
        chunk_s=chunk_s,
        fed_s=0.0,
        last_crystal_at=float("-inf"),
        last_result=None,
        last_text="",
        pending_text="",
        pending_started_at=float("-inf"),
        locked_pitch_hz=float(locked_pitch_hz),
        locked_wpm=float(locked_wpm),
        calibration_summary=str(calibration_summary),
        emit_count=0,
        last_emit_at=float("-inf"),
        ended=False,
    )


def _apply_result_to_column(
    *, res: GgStreamResult, columns: list[ColumnState]
) -> tuple[int, float]:
    drive_strength = _clamp01(max(float(res.confidence), 1.0 - float(res.cost)))
    drive_col = _map_pitch_to_col(float(res.pitch_hz), len(columns))

    col = columns[drive_col]
    col.visible = True
    col.mode = "signal"
    col.stream_hold = 999.0
    col.intensity = max(col.intensity, 0.25 + 0.75 * drive_strength)
    speed = _speed_from_wpm(float(res.speed_wpm))
    if speed > 0:
        col.speed_cps = speed

    return drive_col, drive_strength


def _append_stream(columns: list[ColumnState], drive_col: int, text: str) -> None:
    if not text:
        return
    col = columns[drive_col]
    for ch in text:
        col.stream.append(ch)
    while len(col.stream) > 200:
        col.stream.popleft()


def _apply_stream_result_to_scene(
    *,
    res: GgStreamResult,
    rng: random.Random,
    now: float,
    columns: list[ColumnState],
    crystallizations: list[Crystallization],
    row_base: int,
    last_crystal_at: float,
) -> bool:
    drive_strength = _clamp01(max(float(res.confidence), 1.0 - float(res.cost)))
    drive_col = _map_pitch_to_col(float(res.pitch_hz), len(columns))

    col = columns[drive_col]
    col.visible = True
    col.mode = "signal"
    col.stream_hold = 999.0
    col.intensity = max(col.intensity, 0.25 + 0.75 * drive_strength)
    speed = _speed_from_wpm(float(res.speed_wpm))
    if speed > 0:
        col.speed_cps = speed

    text = _clean_decoded_text(res.text)
    if not text:
        if drive_strength >= 0.20 and float(res.pitch_hz) > 0:
            text = f"CW {res.pitch_hz:.0f}Hz {res.speed_wpm:.0f}WPM"
        else:
            return False

    for ch in text:
        col.stream.append(ch)
    while len(col.stream) > 200:
        col.stream.popleft()

    min_interval_s = 0.7
    if (now - float(last_crystal_at)) < float(min_interval_s):
        return False

    gold = rng.random() < (0.65 + 0.25 * drive_strength)
    if rng.random() < 0.20:
        gold = True

    row = int(row_base) + rng.randint(-3, 3)
    row = max(1, min(len(col.cells) - 3, row))
    fall_rows = rng.randint(4, 10)
    hold_seconds = rng.uniform(1.6, 3.4)
    dissolve_seconds = rng.uniform(1.4, 3.0)
    text_show = text[:24]
    col_pos = drive_col
    crystallizations.append(
        Crystallization(
            text=text_show,
            row=row,
            col=col_pos,
            created_at=now,
            hold_seconds=hold_seconds,
            dissolve_seconds=dissolve_seconds,
            fall_rows=fall_rows,
            gold=gold,
        )
    )
    return True


def _feed_audio_drive(
    *,
    audio: AudioDrive,
    player: AudioPlayer | None,
    rng: random.Random,
    now: float,
    columns: list[ColumnState],
    crystallizations: list[Crystallization],
    row_base: int,
) -> None:
    if audio.ended:
        return
    if audio.index >= int(audio.samples.size):
        audio.ended = True
        return

    chunk = audio.samples[audio.index : audio.index + int(audio.chunk_n)]
    if chunk.size == 0:
        audio.ended = True
        return
    audio.index += int(chunk.size)
    audio.fed_s += audio.chunk_s

    if player is not None:
        player.feed(chunk)

    res = audio.decoder.feed(chunk)
    audio.last_result = res
    if str(res.text).strip():
        audio.emit_count += 1
        audio.last_emit_at = float(now)
    drive_col, drive_strength = _apply_result_to_column(res=res, columns=columns)

    piece = str(res.text).replace("\n", " ")
    piece = " ".join(piece.split())
    if piece:
        audio.last_text = (audio.last_text + piece)[-120:]
        if not audio.pending_text:
            audio.pending_started_at = float(now)
        audio.pending_text = (audio.pending_text + piece)[-48:]
        _append_stream(columns, drive_col, piece)

    pending = str(audio.pending_text)
    pending_age = float(now) - float(audio.pending_started_at)
    should_flush_pending = bool(pending) and (
        len(pending) >= 3 or (" " in pending) or pending_age >= 1.2
    )

    if should_flush_pending:
        created = _apply_stream_result_to_scene(
            res=res,
            rng=rng,
            now=now,
            columns=columns,
            crystallizations=crystallizations,
            row_base=row_base,
            last_crystal_at=audio.last_crystal_at,
        )
        if created:
            crystallizations[-1].text = pending[:24]
            audio.last_crystal_at = now
            audio.pending_text = ""
            audio.pending_started_at = float("-inf")
        return

    if (now - float(audio.last_crystal_at)) > 2.6 and drive_strength >= 0.35:
        fallback = f"CW {res.pitch_hz:.0f}Hz {res.speed_wpm:.0f}WPM"
        created = _apply_stream_result_to_scene(
            res=res,
            rng=rng,
            now=now,
            columns=columns,
            crystallizations=crystallizations,
            row_base=row_base,
            last_crystal_at=audio.last_crystal_at,
        )
        if created:
            crystallizations[-1].text = fallback[:24]
            audio.last_crystal_at = now


def _maybe_start_player(
    *,
    console: Console,
    audio: AudioDrive,
    play_audio: bool,
    audio_gain: float,
) -> AudioPlayer | None:
    if not bool(play_audio):
        return None
    try:
        player = AudioPlayer(
            input_rate=int(audio.sample_rate),
            gain=float(audio_gain),
        )
        player.start()
        return player
    except ImportError as e:
        console.print(f"[dim]音频播放不可用：{e}[/dim]")
        return None


def _step_audio(
    *,
    audio: AudioDrive,
    player: AudioPlayer | None,
    rng: random.Random,
    now: float,
    started_at: float,
    realtime: bool,
    columns: list[ColumnState],
    crystallizations: list[Crystallization],
    row_base: int,
    stop_on_eof: bool,
    seconds: float,
) -> bool:
    if bool(realtime):
        elapsed = now - started_at
        while not audio.ended and audio.fed_s + (0.5 * audio.chunk_s) <= elapsed:
            _feed_audio_drive(
                audio=audio,
                player=player,
                rng=rng,
                now=now,
                columns=columns,
                crystallizations=crystallizations,
                row_base=row_base,
            )
    else:
        _feed_audio_drive(
            audio=audio,
            player=player,
            rng=rng,
            now=now,
            columns=columns,
            crystallizations=crystallizations,
            row_base=row_base,
        )
    return bool(audio.ended and bool(stop_on_eof) and float(seconds) <= 0.0)


def _make_stream(
    *,
    rng: random.Random,
    operator_callsign: str | None,
    registry_snippets: list[str],
) -> deque[str]:
    callsigns = [s for s in registry_snippets if 3 <= len(s) <= 16]
    fallback_calls = [
        "HA7PO",
        "BG9TX",
        "JA1ABC",
        "K1ZZ",
        "DL1AAA",
        "VK2DX",
        "PY2CW",
    ]
    if operator_callsign:
        fallback_calls = [operator_callsign] + fallback_calls
    picked = rng.choice(callsigns) if callsigns else rng.choice(fallback_calls)
    report = rng.choice(["5NN", "599", "5NN TU", "UR 5NN", "TNX"])
    msg = f"DE {picked} {report} "
    return deque(list(msg))


def _pick_registry_snippets(max_items: int) -> list[str]:
    try:
        from echofist.core.kiwi_sources import KiwiSourceRegistry

        registry = KiwiSourceRegistry()
        servers = registry.pick_servers(target=max_items)
        snippets: list[str] = []
        for s in servers:
            text = str(s).strip()
            if text and text not in snippets:
                snippets.append(text)
        return snippets[:max_items]
    except Exception:
        return []


def _init_columns(
    *,
    width: int,
    height: int,
    rng: random.Random,
    operator_callsign: str | None,
    registry_snippets: list[str],
    blank_ratio: float,
    gap_jitter: float,
) -> list[ColumnState]:
    columns: list[ColumnState] = []
    for _ in range(width):
        speed_cps = rng.uniform(6.0, 38.0) * 0.75
        intensity = rng.random() ** 0.35
        base_cells = deque(
            (
                RainCell(
                    char=" " if rng.random() < blank_ratio else _noise_char(rng),
                    energy=(
                        0.0 if rng.random() < blank_ratio else rng.uniform(0.02, 0.10)
                    ),
                    kind="noise",
                )
                for _ in range(height)
            ),
            maxlen=height,
        )
        stream = deque[str]()
        mode = "noise"
        stream_hold = rng.uniform(1.0, 6.0)
        spin_phase = rng.randrange(0, 4)
        visible = rng.random() > (0.05 + 0.18 * gap_jitter)
        gap_hold = rng.uniform(0.15, 1.2)
        if rng.random() < 0.05:
            mode = "signal"
            stream = _make_stream(
                rng=rng,
                operator_callsign=operator_callsign,
                registry_snippets=registry_snippets,
            )
            stream_hold = rng.uniform(2.0, 6.0)
        columns.append(
            ColumnState(
                cells=base_cells,
                carry=0.0,
                speed_cps=speed_cps,
                intensity=intensity,
                mode=mode,
                stream=stream,
                stream_hold=stream_hold,
                spin_phase=spin_phase,
                visible=visible,
                gap_hold=gap_hold,
            )
        )
    return columns


def _step_columns(
    *,
    columns: list[ColumnState],
    height: int,
    rng: random.Random,
    dt: float,
    now: float,
    operator_callsign: str | None,
    registry_snippets: list[str],
    crystallizations: list[Crystallization],
    allow_random_crystals: bool,
    rotate: bool,
    blank_ratio: float,
    gap_jitter: float,
) -> None:
    for i, col in enumerate(columns):
        col.gap_hold -= dt
        if col.gap_hold <= 0.0:
            hide_prob = 0.02 + 0.22 * gap_jitter
            show_prob = 0.08 + 0.32 * gap_jitter
            if col.visible:
                if rng.random() < hide_prob:
                    col.visible = False
                    col.gap_hold = rng.uniform(0.12, 0.70)
                else:
                    col.gap_hold = rng.uniform(0.25, 1.60)
            else:
                if rng.random() < show_prob:
                    col.visible = True
                    col.gap_hold = rng.uniform(0.25, 1.60)
                else:
                    col.gap_hold = rng.uniform(0.12, 0.70)

        col.stream_hold -= dt
        if col.mode == "noise" and col.stream_hold <= 0.0 and rng.random() < 0.07:
            col.mode = "signal"
            col.stream = _make_stream(
                rng=rng,
                operator_callsign=operator_callsign,
                registry_snippets=registry_snippets,
            )
            col.stream_hold = rng.uniform(2.0, 7.0)
        if col.mode == "signal" and col.stream_hold <= 0.0 and rng.random() < 0.25:
            col.mode = "noise"
            col.stream.clear()
            col.stream_hold = rng.uniform(2.0, 7.0)

        steps_float = col.speed_cps * dt + col.carry
        steps = int(steps_float)
        col.carry = steps_float - float(steps)
        if steps <= 0:
            steps = 1 if rng.random() < col.carry else 0
        if steps <= 0:
            continue

        decay = pow(0.88, max(1.0, dt * 12.0))
        col.cells = deque(
            (RainCell(cell.char, cell.energy * decay, cell.kind) for cell in col.cells),
            maxlen=height,
        )

        for _ in range(steps):
            if col.mode == "signal" and col.stream:
                ch = col.stream.popleft()
                energy = rng.uniform(0.82, 1.00)
                if allow_random_crystals and ch.strip() and rng.random() < 0.04:
                    hold_seconds = rng.uniform(1.8, 3.2)
                    dissolve_seconds = rng.uniform(1.1, 2.6)
                    row = (height // 3) + rng.randint(-3, 3)
                    row = max(1, min(height - 3, row))
                    fall_rows = rng.randint(3, 8)
                    gold = rng.random() < 0.78
                    text = "".join(list(col.stream)[:10]).strip() or ch
                    crystallizations.append(
                        Crystallization(
                            text=text,
                            row=row,
                            col=max(0, min(len(columns) - 1, i - 4)),
                            created_at=now,
                            hold_seconds=hold_seconds,
                            dissolve_seconds=dissolve_seconds,
                            fall_rows=fall_rows,
                            gold=gold,
                        )
                    )
                col.cells.appendleft(RainCell(ch, energy, "signal"))
            else:
                if rng.random() < blank_ratio:
                    col.cells.appendleft(RainCell(" ", 0.0, "noise"))
                    continue
                if rotate and rng.random() < 0.35:
                    ch = _ROTATE_POOL[col.spin_phase % len(_ROTATE_POOL)]
                else:
                    ch = _noise_char(rng)
                energy = rng.uniform(0.15, 0.55) * (0.3 + 0.9 * col.intensity)
                col.spin_phase = (col.spin_phase + 1) % 4
                col.cells.appendleft(RainCell(ch, energy, "noise"))


def _crystal_style(crystal: Crystallization, dissolve: float) -> str:
    if crystal.gold:
        if dissolve > 0.85:
            return "dim #5f5f00 on #000000"
        if dissolve > 0.55:
            return "dim #af8700 on #000000"
        return "bold #ffd75f on #000000"
    if dissolve > 0.85:
        return "dim #5f5f5f on #000000"
    if dissolve > 0.55:
        return "dim #a8a8a8 on #000000"
    return "bold #f2f2f2 on #000000"


def _build_crystal_map(
    *,
    crystallizations: list[Crystallization],
    now: float,
    height: int,
    columns_count: int,
    col_gap: int,
    render_width: int,
) -> dict[tuple[int, int], tuple[str, str]]:
    live_crystals = [c for c in crystallizations if c.alive(now)]
    crystal_map: dict[tuple[int, int], tuple[str, str]] = {}
    for c in live_crystals[-4:]:
        dissolve = c.dissolve_ratio(now)
        style = _crystal_style(c, dissolve)

        row = c.row + int(dissolve * float(c.fall_rows))
        row = max(0, min(height - 1, row))
        start_col = max(0, min(columns_count - 1, c.col))
        base_x = start_col * (1 + col_gap)
        raw_text = c.text[: max(0, render_width - base_x)]
        tick = int(now * 20.0)
        for j, ch in enumerate(raw_text):
            if dissolve > 0.0:
                seed = int(c.created_at * 1000.0) ^ (c.row << 16) ^ (c.col << 8)
                seed ^= (j * 131) ^ (tick * 17)
                p = _rand01(seed)
                to_space = p < (dissolve**1.1) * 0.88
                to_noise = (not to_space) and (p < 0.45 * dissolve + 0.06)
                if to_space:
                    continue
                if to_noise:
                    ch = _NOISE_POOL[(seed >> 4) % len(_NOISE_POOL)]
            crystal_map[(row, base_x + j)] = (ch, style)
    return crystal_map


def _char_at(
    *,
    columns: list[ColumnState],
    crystal_map: dict[tuple[int, int], tuple[str, str]],
    row: int,
    x: int,
    col_span: int,
    row_ratio: float,
) -> tuple[str, str]:
    crystal = crystal_map.get((row, x))
    if crystal is not None:
        return crystal
    if x % col_span != 0:
        return (" ", "#000000 on #000000")
    col_index = x // col_span
    if col_index >= len(columns):
        return (" ", "#000000 on #000000")
    if not columns[col_index].visible:
        return (" ", "#000000 on #000000")
    cell = columns[col_index].cells[row]
    style = _cell_style(cell, columns[col_index].intensity, row_ratio)
    return (cell.char, style)


def _render(
    *,
    columns: list[ColumnState],
    height: int,
    col_gap: int,
    render_width: int,
    now: float,
    started_at: float,
    fps: int,
    crystallizations: list[Crystallization],
    status_text: str | None,
) -> Text:
    body = Text(no_wrap=True)

    status = (" | " + str(status_text)) if status_text else ""
    info = (
        f"Matrix Vision  |  cols={len(columns)} gap={col_gap} rows={height}  |  "
        f"t={now - started_at:0.1f}s{status}  |  Ctrl-C 退出"
    )
    body.append(info[: max(0, render_width)], style="bold #00ff87 on #000000")
    body.append("\n")

    crystal_map = _build_crystal_map(
        crystallizations=crystallizations,
        now=now,
        height=height,
        columns_count=len(columns),
        col_gap=col_gap,
        render_width=render_width,
    )

    for row in range(height):
        row_ratio = float(row) / float(max(1, height - 1))
        col_span = 1 + col_gap
        for x in range(render_width):
            ch, style = _char_at(
                columns=columns,
                crystal_map=crystal_map,
                row=row,
                x=x,
                col_span=col_span,
                row_ratio=row_ratio,
            )
            body.append(ch, style=style)
        body.append("\n")

    return body


def run_matrix_vision(
    *,
    seconds: float,
    fps: int,
    seed: int | None,
    use_registry: bool,
    rotate: bool,
    density: float,
    col_gap: int,
    gap_jitter: float,
    wav: str | None,
    chunk_ms: float,
    realtime: bool,
    stop_on_eof: bool,
    play_audio: bool,
    audio_gain: float,
    decode_max_cost: float,
    decode_freq_hz: float | None,
    decode_wpm: float | None,
    decode_freq_min_hz: float,
    decode_freq_max_hz: float,
    calibrate: bool,
    calibrate_seconds: float,
) -> None:
    console = Console()
    max_width = max(40, console.size.width)
    height = max(16, console.size.height)
    rain_height = max(8, height - 2)

    rng = random.Random(seed)
    blank_ratio = _clamp01(1.0 - density)
    gap = max(0, min(4, col_gap))
    jitter = _clamp01(gap_jitter)
    columns_count = max(12, max_width // (1 + gap))
    render_width = (columns_count * (1 + gap)) - gap

    operator_callsign: str | None = None
    try:
        from echofist.config import load_config

        operator_callsign = load_config().qso.default_callsign
    except Exception:
        operator_callsign = None

    registry_snippets = _pick_registry_snippets(max_items=30) if use_registry else []

    columns = _init_columns(
        width=columns_count,
        height=rain_height,
        rng=rng,
        operator_callsign=operator_callsign,
        registry_snippets=registry_snippets,
        blank_ratio=blank_ratio,
        gap_jitter=jitter,
    )
    crystallizations: list[Crystallization] = []
    audio: AudioDrive | None = None
    player: AudioPlayer | None = None
    allow_random_crystals = True
    if wav:
        audio = _init_audio_drive(
            wav=str(wav),
            chunk_ms=float(chunk_ms),
            decode_max_cost=float(decode_max_cost),
            decode_freq_hz=decode_freq_hz,
            decode_wpm=decode_wpm,
            decode_freq_min_hz=float(decode_freq_min_hz),
            decode_freq_max_hz=float(decode_freq_max_hz),
            calibrate=bool(calibrate),
            calibrate_seconds=float(calibrate_seconds),
        )
        player = _maybe_start_player(
            console=console,
            audio=audio,
            play_audio=play_audio,
            audio_gain=audio_gain,
        )
        allow_random_crystals = False

    started_at = time.monotonic()
    last = started_at
    frame_dt = 1.0 / float(max(5, min(30, fps)))
    row_base = max(1, min(rain_height - 3, rain_height // 3))

    with Live(console=console, refresh_per_second=fps, screen=True) as live:
        try:
            while True:
                now = time.monotonic()
                if seconds > 0 and now - started_at >= seconds:
                    break
                dt = max(0.0, min(0.25, now - last))
                last = now

                if audio is not None:
                    should_stop = _step_audio(
                        audio=audio,
                        player=player,
                        rng=rng,
                        now=now,
                        started_at=started_at,
                        realtime=realtime,
                        columns=columns,
                        crystallizations=crystallizations,
                        row_base=row_base,
                        stop_on_eof=stop_on_eof,
                        seconds=seconds,
                    )
                    if should_stop:
                        break

                _step_columns(
                    columns=columns,
                    height=rain_height,
                    rng=rng,
                    dt=dt,
                    now=now,
                    operator_callsign=operator_callsign,
                    registry_snippets=registry_snippets,
                    crystallizations=crystallizations,
                    allow_random_crystals=allow_random_crystals,
                    rotate=rotate,
                    blank_ratio=blank_ratio,
                    gap_jitter=jitter,
                )
                crystallizations = [c for c in crystallizations if c.alive(now)]

                status_text: str | None = None
                if audio is not None and audio.last_result is not None:
                    r = audio.last_result
                    rx = str(audio.last_text)[-32:]
                    pend = str(audio.pending_text)[-12:]
                    lock = ""
                    if float(audio.locked_pitch_hz) > 0.0:
                        lock += f" lock={audio.locked_pitch_hz:.0f}Hz"
                    if float(audio.locked_wpm) > 0.0:
                        lock += f" {audio.locked_wpm:.0f}wpm"
                    emit_age = float("inf")
                    if float(audio.last_emit_at) > 0.0:
                        emit_age = float(now) - float(audio.last_emit_at)
                    emit_badge = (
                        f"emit={audio.emit_count}"
                        if emit_age == float("inf")
                        else f"emit={audio.emit_count}/{emit_age:.1f}s"
                    )
                    cal = str(audio.calibration_summary)
                    status_text = (
                        f"audio pitch={r.pitch_hz:.0f}Hz wpm={r.speed_wpm:.0f}{lock} "
                        f"cost={r.cost:.2f} conf={r.confidence:.2f} "
                        f"{emit_badge} rx={rx!r} pend={pend!r} {cal}"
                    )

                view = _render(
                    columns=columns,
                    height=rain_height,
                    col_gap=gap,
                    render_width=render_width,
                    now=now,
                    started_at=started_at,
                    fps=fps,
                    crystallizations=crystallizations,
                    status_text=status_text,
                )
                live.update(view)

                elapsed = time.monotonic() - now
                sleep_for = frame_dt - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        except KeyboardInterrupt:
            return
        finally:
            if player is not None:
                player.stop()
