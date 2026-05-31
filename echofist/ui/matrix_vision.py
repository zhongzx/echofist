"""
矩阵雨风格的 TUI 视觉预览（仿真驱动）
"""

from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass
from typing import Literal

from rich.console import Console
from rich.live import Live
from rich.text import Text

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
                if ch.strip() and rng.random() < 0.04:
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
) -> Text:
    body = Text(no_wrap=True)

    info = (
        f"Matrix Vision  |  cols={len(columns)} gap={col_gap} rows={height}  |  "
        f"t={now - started_at:0.1f}s  |  Ctrl-C 退出"
    )
    body.append(info[: max(0, render_width)], style="dim #007a3a on #000000")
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

    started_at = time.monotonic()
    last = started_at
    frame_dt = 1.0 / float(max(5, min(30, fps)))

    with Live(console=console, refresh_per_second=fps, screen=True) as live:
        try:
            while True:
                now = time.monotonic()
                if seconds > 0 and now - started_at >= seconds:
                    break
                dt = max(0.0, min(0.25, now - last))
                last = now

                _step_columns(
                    columns=columns,
                    height=rain_height,
                    rng=rng,
                    dt=dt,
                    now=now,
                    operator_callsign=operator_callsign,
                    registry_snippets=registry_snippets,
                    crystallizations=crystallizations,
                    rotate=rotate,
                    blank_ratio=blank_ratio,
                    gap_jitter=jitter,
                )
                crystallizations = [c for c in crystallizations if c.alive(now)]

                view = _render(
                    columns=columns,
                    height=rain_height,
                    col_gap=gap,
                    render_width=render_width,
                    now=now,
                    started_at=started_at,
                    fps=fps,
                    crystallizations=crystallizations,
                )
                live.update(view)

                elapsed = time.monotonic() - now
                sleep_for = frame_dt - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        except KeyboardInterrupt:
            return
