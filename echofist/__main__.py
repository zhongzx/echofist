#!/usr/bin/env python3
"""
EchoFist 主入口文件
AI辅助等幅电报（CW）通讯软件
"""

import asyncio
import sys
import time
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, TypeVar

try:
    import click
    import numpy as np
    from rich.console import Console
    from rich.layout import Layout
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
except ModuleNotFoundError as e:
    print(
        "缺少运行依赖，EchoFist 无法启动。\n"
        f"错误：{e}\n\n"
        "建议使用虚拟环境并安装依赖：\n"
        "  python3 -m venv .venv\n"
        "  source .venv/bin/activate\n"
        "  pip install -r requirements.txt\n",
        file=sys.stderr,
    )
    raise SystemExit(2) from e

try:
    from echofist import __version__
    from echofist.config import load_config
    from echofist.core.audio_playback import AudioPlayer
    from echofist.core.dxsummit import (
        DxSummitError,
        fetch_dxsummit_spots,
        pick_frequency_candidates_mhz,
    )
    from echofist.core.kiwi_client import (
        KiwiReachabilityResult,
        KiwiSDRClient,
        scan_kiwi_reachability,
    )
    from echofist.core.kiwi_sources import (
        KiwiScanHistoryRow,
        KiwiSourceRegistry,
        KiwiSourceSummary,
        extract_servers_from_lines,
        extract_servers_from_text,
        fetch_public_kiwi_sources,
        parse_kiwi_public_text,
    )
    from echofist.core.morse_decoder import GgMorseStreamDecoder, MorseDecoder
    from echofist.core.qso_state import QSOStateMachine
    from echofist.logger import setup_logger
    from echofist.ui.dashboard import Dashboard
    from echofist.ui.i18n import UILocalizer, get_ui_localizer
except ModuleNotFoundError as e:
    print(
        "EchoFist 启动失败：缺少依赖或环境未正确安装。\n"
        f"错误：{e}\n\n"
        "建议：\n"
        "1) 使用 Python 3.10+ 的虚拟环境\n"
        "2) 安装依赖：pip install -r requirements.txt\n",
        file=sys.stderr,
    )
    raise SystemExit(2) from e

console = Console()
logger = setup_logger()

T = TypeVar("T")


class _KeyPoller:
    def __init__(self) -> None:
        self._is_windows = sys.platform.startswith("win")
        self._enabled = sys.stdin.isatty() and sys.stdout.isatty()
        self._old_term_settings: Any | None = None
        self._fd: int | None = None
        self._buffer: deque[str] = deque()

    def __enter__(self) -> "_KeyPoller":
        if not self._enabled:
            return self
        if self._is_windows:
            return self
        import termios
        import tty

        fd = sys.stdin.fileno()
        self._fd = fd
        self._old_term_settings = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: Any | None,
    ) -> None:
        if not self._enabled:
            return
        if self._is_windows:
            return
        if self._old_term_settings is None:
            return
        import termios

        termios.tcsetattr(
            sys.stdin.fileno(),
            termios.TCSADRAIN,
            self._old_term_settings,
        )
        self._old_term_settings = None
        self._fd = None
        self._buffer.clear()

    def _read_char(self, timeout_seconds: float = 0.0) -> str | None:
        if not self._enabled:
            return None
        if self._is_windows:
            import msvcrt

            if not msvcrt.kbhit():
                return None
            return msvcrt.getwch()
        if self._buffer:
            return self._buffer.popleft()
        if self._fd is None:
            return None
        import os
        import select

        r, _, _ = select.select([self._fd], [], [], float(timeout_seconds))
        if not r:
            return None
        try:
            data = os.read(self._fd, 32)
        except BlockingIOError:
            return None
        if not data:
            return None
        text = data.decode("latin-1")
        self._buffer.extend(text)
        return self._buffer.popleft() if self._buffer else None

    def _get_event_windows(
        self,
    ) -> Literal["up", "down", "left", "right", "enter", "esc", "q", "b", "l"] | None:
        ch = self._read_char()
        if ch is None:
            return None
        mapping: dict[str, Literal["enter", "esc", "q", "b", "l"]] = {
            "q": "q",
            "Q": "q",
            "b": "b",
            "B": "b",
            "l": "l",
            "L": "l",
            "\r": "enter",
            "\x1b": "esc",
        }
        mapped = mapping.get(ch)
        if mapped is not None:
            return mapped
        if ch not in {"\x00", "\xe0"}:
            return None
        ch2 = self._read_char()
        if ch2 is None:
            return None
        arrow_map: dict[int, Literal["up", "down", "left", "right"]] = {
            72: "up",
            80: "down",
            75: "left",
            77: "right",
        }
        return arrow_map.get(ord(ch2))

    def _read_escape_sequence(self) -> str:
        seq = "\x1b"
        deadline = time.monotonic() + 0.12
        while len(seq) < 8 and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            ch_next = self._read_char(timeout_seconds=min(0.02, remaining))
            if ch_next is None:
                break
            seq += ch_next
            if seq.startswith("\x1b[") and len(seq) >= 3 and ("@" <= seq[-1] <= "~"):
                break
        return seq

    def _parse_escape_sequence(
        self,
        seq: str,
    ) -> Literal["up", "down", "left", "right", "esc"] | None:
        if seq == "\x1b":
            return "esc"
        if seq.startswith("\x1b[") or seq.startswith("\x1bO"):
            mapping: dict[str, Literal["up", "down", "left", "right"]] = {
                "A": "up",
                "B": "down",
                "C": "right",
                "D": "left",
            }
            return mapping.get(seq[-1])
        return None

    def _get_event_posix(
        self,
    ) -> Literal["up", "down", "left", "right", "enter", "esc", "q", "b", "l"] | None:
        ch = self._read_char()
        if ch is None:
            return None
        mapping: dict[str, Literal["enter", "q", "b", "l"]] = {
            "q": "q",
            "Q": "q",
            "b": "b",
            "B": "b",
            "l": "l",
            "L": "l",
            "\n": "enter",
            "\r": "enter",
        }
        mapped = mapping.get(ch)
        if mapped is not None:
            return mapped
        if ch != "\x1b":
            return None
        seq = self._read_escape_sequence()
        return self._parse_escape_sequence(seq)

    def get_event(
        self,
    ) -> (
        Literal[
            "up",
            "down",
            "left",
            "right",
            "enter",
            "esc",
            "q",
            "b",
            "l",
        ]
        | None
    ):
        if not self._enabled:
            return None
        if self._is_windows:
            return self._get_event_windows()
        return self._get_event_posix()


def _default_server_candidates() -> list[str]:
    return [
        "85.147.201.225:8073",
        "db0ovp.de:8073",
        "ve3hoa.ddns.net:8074",
        "kiwisdr.sdrham.com:8073",
        "sdr.oe3xbu.at:8073",
        "sdr.oe3xwu.at:8073",
        "kiwisdr.ka7u.net:8073",
        "sdr.k5qax.org:8073",
    ]


def _band_presets() -> dict[str, list[tuple[str, float]]]:
    return {
        "40m": [
            ("qrp_calling", 7.030),
            ("common", 7.023),
        ],
        "20m": [
            ("qrp_calling", 14.060),
            ("ncdxf_beacon", 14.100),
        ],
        "17m": [
            ("ncdxf_beacon", 18.110),
        ],
        "15m": [
            ("qrp_calling", 21.060),
            ("ncdxf_beacon", 21.150),
        ],
        "12m": [
            ("ncdxf_beacon", 24.930),
        ],
        "10m": [
            ("qrp_calling", 28.060),
            ("ncdxf_beacon", 28.200),
        ],
    }


def _select_menu(
    *,
    title: str,
    options: Sequence[T],
    render_option: "callable[[T], str]",
    default_index: int = 0,
    help_text: str,
) -> T | None:
    if not options:
        return None
    index = max(0, min(int(default_index), len(options) - 1))

    def build_panel() -> Panel:
        body = Text()
        for i, opt in enumerate(options):
            prefix = "› " if i == index else "  "
            style = "bold cyan" if i == index else "dim"
            body.append(prefix + render_option(opt) + "\n", style=style)
        body.append("\n" + help_text, style="dim")
        return Panel(body, title=title, border_style="cyan")

    with (
        _KeyPoller() as poller,
        Live(
            build_panel(),
            console=console,
            screen=False,
            refresh_per_second=20,
        ) as live,
    ):
        while True:
            event = poller.get_event()
            if event is None:
                continue
            if event == "esc":
                return None
            if event == "enter":
                return options[index]
            if event in {"up", "left"}:
                index = (index - 1) % len(options)
                live.update(build_panel())
            elif event in {"down", "right"}:
                index = (index + 1) % len(options)
                live.update(build_panel())


def _select_language(
    *,
    localizer: UILocalizer,
    supported_languages: tuple[str, ...],
) -> UILocalizer:
    options = list(supported_languages) if supported_languages else ["zh", "en", "ja"]
    t = localizer.t
    labels: dict[str, str] = {
        "zh": t("common.language_zh"),
        "en": t("common.language_en"),
        "ja": t("common.language_ja"),
    }
    default_index = (
        options.index(localizer.language) if localizer.language in options else 0
    )
    selected = _select_menu(
        title=t("common.language_select_title"),
        options=options,
        render_option=lambda s: labels.get(str(s), str(s)),
        default_index=default_index,
        help_text=t("common.menu_help"),
    )
    if selected is None:
        return localizer
    return localizer.with_language(str(selected))


def _prompt_monitor_wizard(
    *,
    servers: tuple[str, ...],
    band: str | None,
    freq: float | None,
    with_default_servers: bool,
    localizer: UILocalizer,
    supported_languages: tuple[str, ...],
) -> tuple[tuple[str, ...], str, float, UILocalizer]:
    return _prompt_monitor_wizard_internal(
        servers=servers,
        band=band,
        freq=freq,
        with_default_servers=with_default_servers,
        localizer=localizer,
        supported_languages=supported_languages,
        select_language=True,
    )


def _prompt_monitor_wizard_internal(
    *,
    servers: tuple[str, ...],
    band: str | None,
    freq: float | None,
    with_default_servers: bool,
    localizer: UILocalizer,
    supported_languages: tuple[str, ...],
    select_language: bool,
) -> tuple[tuple[str, ...], str, float, UILocalizer]:
    if select_language:
        localizer = _select_language(
            localizer=localizer,
            supported_languages=supported_languages,
        )
    t = localizer.t

    presets = _band_presets()
    band_choices = list(presets.keys())

    resolved_servers = servers
    if not resolved_servers:
        candidates = _default_server_candidates() if with_default_servers else []
        primary = _select_menu(
            title=t("wizard.select_primary_server"),
            options=candidates,
            render_option=lambda s: str(s),
            default_index=0,
            help_text=t("common.menu_help"),
        )
        if primary is None:
            raise click.Abort()
        resolved: list[str] = [str(primary)]
        remaining = [s for s in candidates if s != primary]
        if remaining:
            add_backup = _select_menu(
                title=t("wizard.add_backup_server"),
                options=["not_add", "add"],
                render_option=lambda s: t(f"wizard.{s}"),
                default_index=0,
                help_text=t("common.menu_help"),
            )
            if add_backup == "add":
                backup = _select_menu(
                    title=t("wizard.select_backup_server"),
                    options=remaining,
                    render_option=lambda s: str(s),
                    default_index=0,
                    help_text=t("common.menu_help"),
                )
                if backup is None:
                    raise click.Abort()
                resolved.append(str(backup))
        resolved_servers = tuple(resolved)

    resolved_band = band
    if resolved_band is None and freq is None:
        selected_band = _select_menu(
            title=t("wizard.select_band"),
            options=band_choices,
            render_option=lambda s: str(s),
            default_index=(band_choices.index("40m") if "40m" in band_choices else 0),
            help_text=t("common.menu_help"),
        )
        if selected_band is None:
            raise click.Abort()
        resolved_band = str(selected_band)
    if resolved_band is None:
        resolved_band = "40m"

    resolved_freq = freq
    if resolved_freq is None:
        options = presets.get(resolved_band, presets["40m"])
        preset_ids = [preset_id for preset_id, _ in options]
        preset_freqs = dict(options)
        choice = _select_menu(
            title=t("wizard.select_freq"),
            options=preset_ids,
            render_option=lambda s: t(
                f"band_presets.{resolved_band}.{s}",
                freq=float(preset_freqs[str(s)]),
            ),
            default_index=0,
            help_text=t("common.menu_help"),
        )
        if choice is None:
            raise click.Abort()
        resolved_freq = preset_freqs[str(choice)]

    return resolved_servers, resolved_band, float(resolved_freq), localizer


def _prompt_qso_wizard(
    *,
    localizer: UILocalizer,
    supported_languages: tuple[str, ...],
) -> tuple[str, float, str | None, UILocalizer]:
    localizer = _select_language(
        localizer=localizer,
        supported_languages=supported_languages,
    )
    t = localizer.t

    candidates = _default_server_candidates()
    selected_server = _select_menu(
        title=t("home.select_server"),
        options=candidates,
        render_option=lambda s: str(s),
        default_index=0,
        help_text=t("common.menu_help"),
    )
    if selected_server is None:
        raise click.Abort()

    presets = _band_presets()
    band_choices = list(presets.keys())
    selected_band = _select_menu(
        title=t("home.select_band"),
        options=band_choices,
        render_option=lambda s: str(s),
        default_index=(band_choices.index("40m") if "40m" in band_choices else 0),
        help_text=t("common.menu_help"),
    )
    if selected_band is None:
        raise click.Abort()

    band = str(selected_band)
    options = presets.get(band, presets["40m"])
    preset_ids = [preset_id for preset_id, _ in options]
    preset_freqs = dict(options)
    choice = _select_menu(
        title=t("home.select_freq"),
        options=preset_ids,
        render_option=lambda s: t(
            f"band_presets.{band}.{s}",
            freq=float(preset_freqs[str(s)]),
        ),
        default_index=0,
        help_text=t("common.menu_help"),
    )
    if choice is None:
        raise click.Abort()
    freq = float(preset_freqs[str(choice)])

    callsign = click.prompt(
        t("home.callsign_prompt"),
        default=load_config().qso.default_callsign or "",
        show_default=bool(load_config().qso.default_callsign),
    ).strip()
    resolved_callsign = callsign or None
    return str(selected_server), freq, resolved_callsign, localizer


def _run_single_entry() -> None:
    from echofist.config import update_config

    app_config = load_config()
    localizer, supported_languages = get_ui_localizer(app_config.ui.language)
    localizer = print_banner(localizer)

    def pick_action() -> str:
        t = localizer.t
        selected_index = 0
        options: list[str] = ["monitor", "qso", "exit"]

        def render_option(value: str) -> str:
            return t(f"home.{value}")

        def build_panel() -> Panel:
            body = Text()
            for i, opt in enumerate(options):
                prefix = "› " if i == selected_index else "  "
                style = "bold cyan" if i == selected_index else "dim"
                body.append(prefix + render_option(opt) + "\n", style=style)
            body.append("\n" + t("home.help"), style="dim")
            return Panel(body, title=t("home.title"), border_style="cyan")

        with (
            _KeyPoller() as poller,
            Live(
                build_panel(),
                console=console,
                screen=False,
                refresh_per_second=20,
            ) as live,
        ):
            while True:
                event = poller.get_event()
                if event is None:
                    continue
                if event == "esc":
                    return "exit"
                if event == "l":
                    return "language"
                if event == "enter":
                    return options[selected_index]
                if event in {"up", "left"}:
                    selected_index = (selected_index - 1) % len(options)
                    live.update(build_panel())
                    continue
                if event in {"down", "right"}:
                    selected_index = (selected_index + 1) % len(options)
                    live.update(build_panel())
                    continue

    while True:
        action = pick_action()
        if action == "exit":
            return
        if action == "language":
            localizer = _select_language(
                localizer=localizer,
                supported_languages=supported_languages,
            )
            if localizer.language != app_config.ui.language:
                app_config = update_config({"ui": {"language": localizer.language}})
            continue
        if action == "monitor":
            resolved_servers: tuple[str, ...] = ()
            resolved_band: str | None = None
            resolved_freq: float | None = None
            (
                resolved_servers,
                resolved_band,
                resolved_freq,
                localizer,
            ) = _prompt_monitor_wizard_internal(
                servers=resolved_servers,
                band=resolved_band,
                freq=resolved_freq,
                with_default_servers=True,
                localizer=localizer,
                supported_languages=supported_languages,
                select_language=False,
            )
            if localizer.language != app_config.ui.language:
                app_config = update_config({"ui": {"language": localizer.language}})
            result = asyncio.run(
                monitor_mode(
                    resolved_servers,
                    float(resolved_freq),
                    500,
                    "cw",
                    "",
                    None,
                    False,
                    0.4,
                    precheck=True,
                    precheck_concurrency=5,
                    precheck_timeout=1.2,
                    precheck_verify_http=True,
                    with_registry=True,
                    registry_target=50,
                    learn=True,
                    max_store=int(load_config().kiwi_sources.max_total),
                    with_default_servers=True,
                    auto_switch=True,
                    interactive=True,
                    localizer=localizer,
                    supported_languages=supported_languages,
                )
            )
            if result == "restart":
                continue
            return
        if action == "qso":
            server, freq, callsign, localizer = _prompt_qso_wizard(
                localizer=localizer,
                supported_languages=supported_languages,
            )
            if localizer.language != app_config.ui.language:
                app_config = update_config({"ui": {"language": localizer.language}})
            asyncio.run(
                qso_mode(
                    server=server,
                    freq=freq,
                    callsign=callsign,
                    auto_suggest=False,
                    password="",
                    play_audio=False,
                    audio_gain=0.4,
                )
            )
            return


def print_banner(localizer: UILocalizer | None = None) -> UILocalizer:
    """打印应用横幅"""
    if localizer is None:
        try:
            localizer = get_ui_localizer(load_config().ui.language)[0]
        except Exception:
            localizer = get_ui_localizer()[0]
    t = localizer.t

    banner = Text()
    banner.append("EchoFist ", style="bold cyan")
    banner.append(f'({t("dashboard.app_tagline")})', style="italic")
    banner.append("\n")
    banner.append(t("banner.subtitle"), style="dim")
    banner.append("\n" + t("banner.version", version=__version__), style="dim")

    console.print(Panel(banner, border_style="cyan"))
    console.print()
    return localizer


def print_kiwi_servers(servers: list) -> None:
    """显示可用的KiwiSDR服务器列表"""
    if not servers:
        console.print("[yellow]未找到可用的KiwiSDR服务器[/yellow]")
        return

    table = Table(
        title="可用的KiwiSDR服务器", show_header=True, header_style="bold magenta"
    )
    table.add_column("名称", style="cyan")
    table.add_column("位置", style="green")
    table.add_column("频率范围", style="yellow")
    table.add_column("用户数", style="blue")
    table.add_column("SNR", style="red")

    for server in servers[:10]:  # 只显示前10个
        table.add_row(
            server.get("name", "未知"),
            server.get("location", "未知"),
            server.get("freq_range", "0-30MHz"),
            f"{server.get('users', 0)}/{server.get('max_users', 4)}",
            f"{server.get('snr', 0)}dB",
        )

    console.print(table)


def print_kiwi_scan_results(results: list[KiwiReachabilityResult]) -> None:
    if not results:
        console.print("[yellow]未提供扫描目标[/yellow]")
        return

    table = Table(title="KiwiSDR 可达性扫描", show_header=True, header_style="bold")
    table.add_column("服务器", style="cyan", no_wrap=True)
    table.add_column("TCP", style="green", justify="center", no_wrap=True)
    table.add_column("延迟", style="yellow", justify="right", no_wrap=True)
    table.add_column("/VER", style="magenta", justify="right", no_wrap=True)
    table.add_column("TS", style="blue", justify="right", no_wrap=True)
    table.add_column("错误", style="red")

    def fmt_latency(v: float | None) -> str:
        if v is None:
            return "-"
        if v >= 1000.0:
            return f"{v/1000.0:.2f}s"
        return f"{v:.0f}ms"

    for r in sorted(
        results,
        key=lambda x: (0 if x.tcp_ok else 1, x.latency_ms or 10_000.0, x.server),
    ):
        tcp_text = "✓" if r.tcp_ok else "✗"
        http_text = "-" if r.http_status is None else str(r.http_status)
        ts_text = "-" if r.kiwi_ts is None else str(r.kiwi_ts)
        err = r.error or ""
        table.add_row(
            r.server,
            tcp_text,
            fmt_latency(r.latency_ms),
            http_text,
            ts_text,
            err,
        )

    console.print(table)


def print_kiwi_registry_summaries(items: list[KiwiSourceSummary]) -> None:
    if not items:
        console.print("[yellow]注册表为空[/yellow]")
        return

    table = Table(title="KiwiSDR 源注册表", show_header=True, header_style="bold")
    table.add_column("服务器", style="cyan", no_wrap=True)
    table.add_column("启用", style="green", justify="center", no_wrap=True)
    table.add_column("评分", style="yellow", justify="right", no_wrap=True)
    table.add_column("成功/失败", style="magenta", justify="right", no_wrap=True)
    table.add_column("连败", style="red", justify="right", no_wrap=True)
    table.add_column("延迟", style="blue", justify="right", no_wrap=True)

    def fmt_latency(v: float | None) -> str:
        if v is None:
            return "-"
        if v >= 1000.0:
            return f"{v/1000.0:.2f}s"
        return f"{v:.0f}ms"

    for it in items:
        table.add_row(
            it.server,
            "✓" if it.enabled else "✗",
            f"{it.score:.3f}",
            f"{it.successes}/{it.failures}",
            str(it.consecutive_failures),
            fmt_latency(it.last_latency_ms),
        )

    console.print(table)


def print_kiwi_history(rows: list[KiwiScanHistoryRow]) -> None:
    if not rows:
        console.print("[yellow]暂无历史记录[/yellow]")
        return

    table = Table(title="扫描历史", show_header=True, header_style="bold")
    table.add_column("时间", style="cyan", no_wrap=True)
    table.add_column("TCP", style="green", justify="center", no_wrap=True)
    table.add_column("延迟", style="yellow", justify="right", no_wrap=True)
    table.add_column("/VER", style="magenta", justify="right", no_wrap=True)
    table.add_column("TS", style="blue", justify="right", no_wrap=True)
    table.add_column("错误", style="red")

    def fmt_latency(v: float | None) -> str:
        if v is None:
            return "-"
        if v >= 1000.0:
            return f"{v/1000.0:.2f}s"
        return f"{v:.0f}ms"

    for r in rows:
        table.add_row(
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.ts)),
            "✓" if r.tcp_ok else "✗",
            fmt_latency(r.latency_ms),
            "-" if r.http_status is None else str(r.http_status),
            "-" if r.kiwi_ts is None else str(r.kiwi_ts),
            r.error or "",
        )

    console.print(table)


def _server_list_format_help() -> str:
    return (
        "请粘贴服务器列表，格式要求：每行一个 host:port（端口 8000-9000）\n"
        "示例：\n"
        "  db0ovp.de:8073\n"
        "  85.147.201.225:8073\n"
        "\n"
        "粘贴完成后：直接连按两次回车结束（推荐），或输入 END 结束，或 Ctrl-D 结束。"
    )


def _ai_prompt_templates() -> list[str]:
    return [
        (
            "你是一个数据清洗助手。请从我提供的网页复制文本中提取所有 KiwiSDR 服务器地址。\n"
            "输出要求：\n"
            "1) 只输出纯文本，不要解释\n"
            "2) 每行一个 host:port\n"
            "3) 端口必须在 8000-9000\n"
            "4) 去重\n"
            "5) 不要输出任何其它内容（不要标题/序号/代码块标记）\n"
            "\n"
            "原始文本如下：\n"
            "<<<TEXT_START>>>\n"
            "{PASTE_HERE}\n"
            "<<<TEXT_END>>>"
        ),
        (
            "请把下面的原始文本整理成 KiwiSDR 服务器列表。\n"
            "输出要求：每行一个 host:port；如果只出现了 host 没有端口，则默认 :8073。\n"
            "仅输出列表本身，不要解释、不要编号、不要代码块。\n"
            "\n"
            "原始文本：\n"
            "<<<TEXT_START>>>\n"
            "{PASTE_HERE}\n"
            "<<<TEXT_END>>>"
        ),
        (
            "请执行严格抽取并校验：\n"
            "- 只保留形如 domain:port 或 ipv4:port 的条目\n"
            "- 端口范围必须是 8000-9000\n"
            "- 去重\n"
            "- 输出每行一个 host:port，不要任何额外文本\n"
            "\n"
            "原始文本：\n"
            "<<<TEXT_START>>>\n"
            "{PASTE_HERE}\n"
            "<<<TEXT_END>>>"
        ),
    ]


def _read_pasted_block() -> str:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return sys.stdin.read()
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "END":
            break
        lines.append(line)
    return "\n".join(lines)


def _read_servers_block(
    *,
    max_lines: int = 50_000,
    max_servers: int = 5_000,
) -> tuple[list[str], int, int, bool]:
    def iter_lines() -> Sequence[str]:
        lines: list[str] = []
        n = 0
        blanks = 0
        started = False
        while True:
            if n >= int(max_lines):
                break
            try:
                line = input()
            except EOFError:
                break
            stripped = line.strip()
            if stripped:
                started = True
                blanks = 0
            else:
                blanks += 1
                if started and blanks >= 2:
                    break
            if stripped.upper() == "END":
                break
            lines.append(line)
            n += 1
        return lines

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        content = sys.stdin.read()
        servers, invalid = extract_servers_from_text(content)
        lines_read = content.count("\n") + (1 if content.strip() else 0)
        return servers, int(invalid), int(lines_read), False

    lines = iter_lines()
    return extract_servers_from_lines(
        lines,
        max_servers=max_servers,
    )


async def monitor_mode(
    servers: tuple[str, ...],
    freq: float,
    bandwidth: int = 500,
    mode: str = "am",
    password: str = "",
    ident_user: str | None = None,
    play_audio: bool = False,
    audio_gain: float = 0.4,
    *,
    precheck: bool = False,
    precheck_concurrency: int = 5,
    precheck_timeout: float = 1.2,
    precheck_verify_http: bool = True,
    with_registry: bool = True,
    registry_target: int = 50,
    learn: bool = True,
    max_store: int = 1000,
    with_default_servers: bool = True,
    auto_switch: bool = True,
    interactive: bool = False,
    localizer: UILocalizer | None = None,
    supported_languages: tuple[str, ...] | None = None,
) -> Literal["exit", "restart"]:
    """监听模式"""
    from echofist.config import update_config

    if localizer is None or supported_languages is None:
        lang = load_config().ui.language
        localizer, supported_languages = get_ui_localizer(lang)
    t = localizer.t

    registry: KiwiSourceRegistry | None = None
    registry_candidates: list[str] = []
    if (with_registry and not interactive) or (learn and precheck):
        try:
            registry = KiwiSourceRegistry()
        except Exception:
            registry = None
    if with_registry and not interactive and registry is not None:
        registry_candidates = registry.pick_servers(target=registry_target)

    default_servers = _default_server_candidates()
    server_candidates: list[str] = []
    if interactive:
        base_candidates = list(servers)
    else:
        defaults = default_servers if with_default_servers else []
        base_candidates = list(servers) + registry_candidates + list(defaults)
    for s in base_candidates:
        if s and s not in server_candidates:
            server_candidates.append(s)
    if not server_candidates:
        raise click.ClickException(t("monitor.no_servers"))

    if precheck and len(server_candidates) > 1:
        original_candidates = list(server_candidates)
        scan_results = await scan_kiwi_reachability(
            server_candidates,
            concurrency=precheck_concurrency,
            timeout_seconds=precheck_timeout,
            verify_http=precheck_verify_http,
        )
        added = 0
        disabled = 0
        if learn and registry is not None:
            try:
                added, disabled = registry.record_scans(
                    scan_results,
                    max_total=max_store,
                )
            except Exception as e:
                console.print(
                    f"[dim]注册表写入失败，已跳过学习：{type(e).__name__}[/dim]"
                )
        by_server: dict[str, KiwiReachabilityResult] = {
            r.server: r for r in scan_results
        }
        reachable = [
            s for s in server_candidates if by_server.get(s) and by_server[s].tcp_ok
        ]
        reachable_sorted = sorted(
            reachable,
            key=lambda s: (
                by_server[s].latency_ms is None,
                by_server[s].latency_ms or 10_000.0,
                s,
            ),
        )
        reachable_set = set(reachable)
        unreachable = [s for s in server_candidates if s not in reachable_set]
        server_candidates = reachable_sorted + unreachable
        if server_candidates and original_candidates:
            best = server_candidates[0]
            if best != original_candidates[0]:
                console.print(f'[dim]{t("monitor.precheck_best", server=best)}[/dim]')
        if learn and (added > 0 or disabled > 0):
            msg = t(
                "monitor.precheck_learn",
                added=added,
                disabled=disabled,
            )
            console.print(f"[dim]{msg}[/dim]")

    server_index = 0
    current_server = server_candidates[server_index]
    client: KiwiSDRClient | None = None
    decoder = MorseDecoder()
    dashboard = Dashboard(localizer=localizer)
    player: AudioPlayer | None = None
    audio_chunks_total = 0
    window_start = asyncio.get_running_loop().time()
    window_chunks = 0
    chunks_rate = 0.0
    last_rms = 0.0
    last_reconnect_attempt = 0.0
    reconnect_count = 0
    server_switch_count = 0
    consecutive_reconnects = 0
    last_good_audio_at = time.monotonic()
    last_switch_at = time.monotonic()
    server_fail_until: dict[str, float] = {}
    last_audio_ok_recorded_at = 0.0
    audio_ok_record_interval_seconds = 20.0

    try:
        app_config = load_config()
        reconnect_warn_seconds = 6.0
        reconnect_after_seconds = 20.0
        switch_after_seconds = 60.0
        server_cooldown_seconds = float(app_config.kiwi_sdr.server_cooldown_seconds)
        min_switch_interval_seconds = 30.0

        async def connect_and_start(
            target_server: str,
            *,
            count_as_reconnect: bool,
        ) -> KiwiSDRClient:
            nonlocal reconnect_count, consecutive_reconnects
            new_client = KiwiSDRClient(
                target_server,
                password=password,
                ident_user=ident_user,
            )
            await new_client.connect()
            await new_client.set_frequency(freq)
            await new_client.set_mode(mode)
            await new_client.set_bandwidth(bandwidth)
            await new_client.start_audio_stream()
            if count_as_reconnect:
                reconnect_count += 1
                consecutive_reconnects += 1
            return new_client

        connected = False
        for idx, candidate in enumerate(server_candidates):
            try:
                server_index = idx
                current_server = candidate
                dashboard.update(
                    is_connected=False,
                    connection_state="connecting",
                    server=current_server,
                    play_audio_enabled=play_audio,
                    error_message=None,
                )
                client = await connect_and_start(
                    current_server,
                    count_as_reconnect=False,
                )
                connected = True
                break
            except Exception as e:
                logger.warning(f"初始连接失败: {candidate} ({e})")
                server_fail_until[candidate] = (
                    time.monotonic() + server_cooldown_seconds
                )
                client = None

        if not connected or client is None:
            if interactive:
                console.print(
                    Panel(
                        t("monitor.connect_failed_body"),
                        title=t("monitor.connect_failed_title"),
                        border_style="red",
                    )
                )
                return "restart"
            raise ConnectionError(t("monitor.connect_failed_any"))
        dashboard.update(
            is_connected=True,
            connection_state=None,
            server=current_server,
            play_audio_enabled=play_audio,
            error_message=None,
        )
        console.print(f'[green]{t("monitor.connect_ok")}[/green]')

        if play_audio:
            player = AudioPlayer(
                input_rate=decoder.sample_rate,
                gain=audio_gain,
            )
            player.start()

        # 创建实时显示
        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="waterfall", ratio=2),
            Layout(name="decoded", ratio=3),
            Layout(name="status", size=13),
        )

        control: Literal["exit", "restart"] = "exit"
        with (
            _KeyPoller() as poller,
            Live(
                layout,
                console=console,
                screen=False,
                refresh_per_second=4,
            ),
        ):
            ui_refresh_interval = 1.0 / float(max(1.0, app_config.ui.refresh_rate))
            last_render_at = time.monotonic() - ui_refresh_interval
            while True:
                event = poller.get_event()
                if event == "q":
                    control = "exit"
                    break
                if event == "b":
                    control = "restart"
                    break
                if event == "l":
                    localizer = _select_language(
                        localizer=localizer,
                        supported_languages=supported_languages,
                    )
                    update_config({"ui": {"language": localizer.language}})
                    t = localizer.t
                    dashboard.localizer = localizer
                    layout["header"].update(dashboard.render_header())
                    layout["waterfall"].update(dashboard.render_waterfall())
                    layout["decoded"].update(dashboard.render_decoded_text())
                    layout["status"].update(dashboard.render_status())
                    continue

                # 获取音频数据
                audio_data = await client.get_audio_chunk(timeout_seconds=0.1)
                now = asyncio.get_running_loop().time()
                audio_age = client.get_last_audio_age_seconds()
                if audio_age < 0.5:
                    last_good_audio_at = time.monotonic()
                    consecutive_reconnects = 0
                    if registry is not None:
                        mono_now = time.monotonic()
                        if (
                            mono_now - last_audio_ok_recorded_at
                            >= audio_ok_record_interval_seconds
                        ):
                            registry.record_audio_health(
                                server=current_server,
                                ok=True,
                                max_total=max_store,
                            )
                            last_audio_ok_recorded_at = mono_now
                dt = now - window_start
                if dt >= 1.0:
                    chunks_rate = window_chunks / dt
                    window_start = now
                    window_chunks = 0
                if audio_data is None:
                    stalled_seconds = time.monotonic() - last_good_audio_at
                    should_reconnect = audio_age >= reconnect_after_seconds
                    should_switch = (
                        auto_switch
                        and len(server_candidates) > 1
                        and stalled_seconds >= switch_after_seconds
                        and consecutive_reconnects >= 2
                        and (time.monotonic() - last_switch_at)
                        >= min_switch_interval_seconds
                    )
                    if should_switch:
                        old_server = current_server
                        n_candidates = len(server_candidates)
                        next_index = (server_index + 1) % n_candidates
                        candidate_indices = [
                            (next_index + i) % n_candidates for i in range(n_candidates)
                        ]
                        consecutive_reconnects = 0
                        dashboard.update(
                            is_connected=False,
                            connection_state="switching",
                            server=current_server,
                            error_message=t(
                                "monitor.switch_prepare",
                                old_server=old_server,
                            ),
                            reconnect_count=reconnect_count,
                            server_switch_count=server_switch_count,
                        )
                        layout["header"].update(dashboard.render_header())
                        layout["waterfall"].update(dashboard.render_waterfall())
                        layout["decoded"].update(dashboard.render_decoded_text())
                        layout["status"].update(dashboard.render_status())
                        if player is not None:
                            player.clear()
                        if registry is not None:
                            registry.record_audio_health(
                                server=old_server,
                                ok=False,
                                max_total=max_store,
                            )
                        try:
                            await client.disconnect()
                        except Exception:
                            pass
                        await asyncio.sleep(0.4)
                        switched = False
                        last_error: str | None = None
                        for idx in candidate_indices:
                            candidate = server_candidates[idx]
                            fail_until = server_fail_until.get(candidate, 0.0)
                            if time.monotonic() < fail_until:
                                continue
                            dashboard.update(
                                server=candidate,
                                error_message=t(
                                    "monitor.switch_now",
                                    old_server=old_server,
                                    new_server=candidate,
                                ),
                            )
                            layout["header"].update(dashboard.render_header())
                            layout["status"].update(dashboard.render_status())
                            try:
                                client = await connect_and_start(
                                    candidate,
                                    count_as_reconnect=True,
                                )
                                current_server = candidate
                                server_index = idx
                                server_switch_count += 1
                                if registry is not None:
                                    registry.record_monitor_event(
                                        server=old_server,
                                        event_type="switch",
                                        from_server=old_server,
                                        to_server=candidate,
                                        detail=f"stalled={stalled_seconds:.1f}",
                                        max_total=max_store,
                                    )
                                loop_now = asyncio.get_running_loop().time()
                                window_start = loop_now
                                window_chunks = 0
                                dashboard.update(
                                    is_connected=True,
                                    connection_state=None,
                                    server=current_server,
                                    error_message=None,
                                    server_switch_count=server_switch_count,
                                )
                                last_good_audio_at = time.monotonic()
                                last_switch_at = time.monotonic()
                                switched = True
                                break
                            except Exception as e:
                                last_error = str(e)
                                server_fail_until[candidate] = (
                                    time.monotonic() + server_cooldown_seconds
                                )
                                continue

                        if not switched:
                            dashboard.update(
                                error_message=t(
                                    "monitor.switch_failed",
                                    error=last_error,
                                ),
                                server_switch_count=server_switch_count,
                            )
                        await asyncio.sleep(0.2)
                        continue

                    if should_reconnect:
                        mono_now = time.monotonic()
                        if mono_now - last_reconnect_attempt >= 2.0:
                            last_reconnect_attempt = mono_now
                            dashboard.update(
                                frequency=freq,
                                bandwidth=bandwidth,
                                mode=mode,
                                signal_strength=client.get_signal_strength(),
                                is_connected=False,
                                connection_state="reconnecting",
                                error_message=t(
                                    "monitor.reconnect_audio_stalled",
                                    seconds=audio_age,
                                ),
                                server=current_server,
                                audio_chunks_total=audio_chunks_total,
                                audio_chunks_rate=chunks_rate,
                                audio_queue_size=client.get_audio_queue_size(),
                                audio_rms=last_rms,
                                audio_last_age=audio_age,
                                playback_buffer_ms=(
                                    player.buffered_ms() if player else 0.0
                                ),
                                reconnect_count=reconnect_count,
                                server_switch_count=server_switch_count,
                            )
                            layout["header"].update(dashboard.render_header())
                            layout["waterfall"].update(dashboard.render_waterfall())
                            layout["decoded"].update(dashboard.render_decoded_text())
                            layout["status"].update(dashboard.render_status())
                            if player is not None:
                                player.clear()
                            if registry is not None:
                                registry.record_audio_health(
                                    server=current_server,
                                    ok=False,
                                    max_total=max_store,
                                )
                            if registry is not None:
                                registry.record_monitor_event(
                                    server=current_server,
                                    event_type="reconnect",
                                    detail=f"audio_age={audio_age:.1f}",
                                    max_total=max_store,
                                )
                            try:
                                await client.disconnect()
                            except Exception:
                                pass
                            await asyncio.sleep(0.4)
                            try:
                                client = await connect_and_start(
                                    current_server,
                                    count_as_reconnect=True,
                                )
                                loop_now = asyncio.get_running_loop().time()
                                window_start = loop_now
                                window_chunks = 0
                                dashboard.update(
                                    is_connected=True,
                                    connection_state=None,
                                    server=current_server,
                                    error_message=None,
                                )
                                last_good_audio_at = time.monotonic()
                            except Exception as e:
                                server_fail_until[current_server] = (
                                    time.monotonic() + server_cooldown_seconds
                                )
                                if auto_switch and len(server_candidates) > 1:
                                    dashboard.update(
                                        connection_state="switching",
                                        error_message=t(
                                            "monitor.reconnect_failed_switching",
                                            error=str(e),
                                        ),
                                    )
                                else:
                                    dashboard.update(
                                        error_message=t(
                                            "monitor.reconnect_failed",
                                            error=str(e),
                                        ),
                                    )
                    else:
                        if audio_age >= reconnect_warn_seconds:
                            dashboard.update(
                                error_message=t(
                                    "monitor.audio_paused_wait",
                                    seconds=audio_age,
                                ),
                            )
                    dashboard.update(
                        frequency=freq,
                        bandwidth=bandwidth,
                        mode=mode,
                        signal_strength=client.get_signal_strength(),
                        is_connected=client.connected,
                        connection_state=None,
                        server=current_server,
                        audio_chunks_total=audio_chunks_total,
                        audio_chunks_rate=chunks_rate,
                        audio_queue_size=client.get_audio_queue_size(),
                        audio_rms=last_rms,
                        audio_last_age=audio_age,
                        playback_buffer_ms=(player.buffered_ms() if player else 0.0),
                        reconnect_count=reconnect_count,
                        server_switch_count=server_switch_count,
                    )
                    mono_now = time.monotonic()
                    if mono_now - last_render_at >= ui_refresh_interval:
                        last_render_at = mono_now
                        layout["header"].update(dashboard.render_header())
                        layout["waterfall"].update(dashboard.render_waterfall())
                        layout["decoded"].update(dashboard.render_decoded_text())
                        layout["status"].update(dashboard.render_status())
                    await asyncio.sleep(0.05)
                    continue
                drained = client.drain_audio_chunks(max_chunks=8)
                if drained:
                    drained.insert(0, audio_data)
                    audio_data = drained[-1]
                else:
                    drained = [audio_data]

                if player is not None:
                    for chunk in drained:
                        player.feed(chunk)

                # 解码摩尔斯电码
                decoded_text, confidence = decoder.decode(audio_data)
                audio_chunks_total += len(drained)
                window_chunks += len(drained)
                last_rms = float(np.sqrt(np.mean(audio_data * audio_data)))

                # 更新仪表板
                dashboard.update(
                    frequency=freq,
                    bandwidth=bandwidth,
                    mode=mode,
                    decoded_text=decoded_text,
                    confidence=confidence,
                    signal_strength=client.get_signal_strength(),
                    is_connected=client.connected,
                    connection_state=None,
                    server=current_server,
                    audio_chunks_total=audio_chunks_total,
                    audio_chunks_rate=chunks_rate,
                    audio_queue_size=client.get_audio_queue_size(),
                    audio_rms=last_rms,
                    audio_last_age=audio_age,
                    playback_buffer_ms=player.buffered_ms() if player else 0.0,
                    reconnect_count=reconnect_count,
                    server_switch_count=server_switch_count,
                )

                mono_now = time.monotonic()
                if mono_now - last_render_at >= ui_refresh_interval:
                    last_render_at = mono_now
                    layout["header"].update(dashboard.render_header())
                    layout["waterfall"].update(dashboard.render_waterfall())
                    layout["decoded"].update(dashboard.render_decoded_text())
                    layout["status"].update(dashboard.render_status())

                await asyncio.sleep(0)

        return control

    except KeyboardInterrupt:
        console.print(f'\n[yellow]{t("monitor.stop_listening")}[/yellow]')
        return "exit"
    except Exception as e:
        logger.error(t("monitor.listen_error", error=str(e)))
        console.print(f'[red]{t("monitor.error_prefix", error=str(e))}[/red]')
        return "exit"
    finally:
        if client:
            disconnect_task = asyncio.create_task(client.disconnect())
            deadline = time.monotonic() + 3.2
            shown: set[str] = set()
            while True:
                for ev in client.drain_events():
                    if ev.name == "disconnecting" and ev.name not in shown:
                        shown.add(ev.name)
                        console.print(f'[dim]{t("monitor.disconnecting")}[/dim]')
                    if ev.name == "disconnected" and ev.name not in shown:
                        shown.add(ev.name)
                        console.print(f'[dim]{t("monitor.disconnected")}[/dim]')
                if disconnect_task.done():
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.05)
            try:
                await asyncio.wait_for(disconnect_task, timeout=0.1)
            except Exception:
                pass
        if player is not None:
            player.stop()
        if registry is not None:
            registry.close()


async def probe_mode(
    server: str,
    freq: float,
    bandwidth: int,
    mode: str,
    password: str,
    ident_user: str | None,
    seconds: float,
) -> None:
    client = KiwiSDRClient(server, password=password, ident_user=ident_user)
    decoder = MorseDecoder()

    await client.connect()
    await client.set_frequency(freq)
    await client.set_mode(mode)
    await client.set_bandwidth(bandwidth)
    await client.start_audio_stream()

    start = asyncio.get_running_loop().time()
    chunks = 0
    decoded_lines = 0
    last_rssi = 0.0

    while asyncio.get_running_loop().time() - start < seconds:
        audio_data = await client.get_audio_chunk()
        if audio_data is None:
            await asyncio.sleep(0.05)
            continue
        chunks += 1
        last_rssi = client.get_signal_strength()
        decoded_text, confidence = decoder.decode(audio_data)
        if decoded_text and confidence >= 0.7:
            decoded_lines += 1
            console.print(f"[dim]{decoded_text}[/dim]")

    await client.disconnect()
    console.print(
        Panel(
            "\n".join(
                [
                    f"服务器: {server}",
                    f"模式: {mode.upper()}",
                    f"频率: {freq:.3f} MHz",
                    f"采样块: {chunks}",
                    f"最后信号强度: {last_rssi:.1f} dBm",
                    f"高置信度解码行数: {decoded_lines}",
                ]
            ),
            border_style="cyan",
            title="Probe 结果",
        )
    )


async def listen_mode(
    servers: tuple[str, ...],
    freq: float,
    bandwidth: int,
    mode: str,
    password: str,
    ident_user: str | None,
    *,
    seconds: float,
    play_audio: bool,
    audio_gain: float,
    scan_range: str | None,
    scan_step_hz: int,
    scan_dwell_seconds: float,
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    precheck_concurrency: int,
    precheck_timeout: float,
    precheck_verify_http: bool,
    precheck_fetch_status: bool,
    learn: bool,
    max_store: int,
) -> None:
    registry: KiwiSourceRegistry | None = None
    candidates: list[str] = []
    try:
        if with_registry or learn:
            try:
                registry = KiwiSourceRegistry()
            except Exception:
                registry = None
        if with_registry and registry is not None:
            candidates.extend(registry.pick_servers(target=registry_target))
        if with_default_servers:
            candidates.extend(_default_server_candidates())
        candidates.extend(list(servers))

        seen: set[str] = set()
        server_candidates: list[str] = []
        for s in candidates:
            text = str(s).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            server_candidates.append(text)

        if not server_candidates:
            raise click.ClickException("没有可用的候选电台")

        scan_results = await scan_kiwi_reachability(
            server_candidates,
            concurrency=precheck_concurrency,
            timeout_seconds=precheck_timeout,
            verify_http=precheck_verify_http,
            fetch_status=precheck_fetch_status,
        )
        if learn and registry is not None:
            try:
                registry.record_scans(scan_results, max_total=max_store)
            except Exception as e:
                console.print(
                    f"[dim]注册表写入失败，已跳过学习：{type(e).__name__}[/dim]"
                )

        ok = []
        for r in scan_results:
            if not r.tcp_ok:
                continue
            if (
                precheck_fetch_status
                and r.status_ok
                and r.users is not None
                and r.users_max is not None
                and int(r.users) >= int(r.users_max)
            ):
                continue
            ok.append(r)
        if not ok:
            ok = [r for r in scan_results if r.tcp_ok]
        if not ok:
            raise click.ClickException("候选电台全部不可达")

        ok.sort(
            key=lambda r: (
                r.latency_ms is None,
                float(r.latency_ms or 10_000.0),
                r.server,
            )
        )
        best = ok[0]

        users_text = "?"
        if best.users is not None and best.users_max is not None:
            users_text = f"{best.users}/{best.users_max}"
        latency_text = "?"
        if best.latency_ms is not None:
            latency_text = f"{best.latency_ms:.1f}"

        scan_text = "否"
        if scan_range is not None and str(scan_range).strip():
            raw = str(scan_range).strip()
            parts = raw.split("-", 1)
            if len(parts) != 2:
                raise click.ClickException(f"无效的扫描范围: {raw}")
            try:
                a = float(parts[0].strip())
                b = float(parts[1].strip())
            except ValueError as e:
                raise click.ClickException(f"无效的扫描范围: {raw}") from e
            lo = min(a, b)
            hi = max(a, b)
            if not (1.8 <= lo <= 30.0 and 1.8 <= hi <= 30.0):
                raise click.ClickException(f"扫描范围超出业余段(1.8-30MHz): {lo}-{hi}")
            if hi - lo < 0.000_001:
                raise click.ClickException(f"扫描范围过窄: {lo}-{hi}")
            scan_text = (
                f"是 ({lo:.3f}-{hi:.3f} MHz, step={int(scan_step_hz)} Hz, "
                f"dwell={float(scan_dwell_seconds):.1f}s)"
            )

        console.print(
            Panel(
                "\n".join(
                    [
                        f"候选数: {len(server_candidates)}",
                        f"选择: {best.server}",
                        f"延迟(ms): {latency_text}",
                        f"用户数: {users_text}",
                        f"模式: {mode.upper()}",
                        f"频率: {freq:.3f} MHz",
                        f"带宽: {bandwidth} Hz",
                        f"播放: {'是' if play_audio else '否'}",
                        f"扫描: {scan_text}",
                    ]
                ),
                title="Listen 计划",
                border_style="cyan",
            )
        )
    finally:
        if registry is not None:
            registry.close()

    client = KiwiSDRClient(best.server, password=password, ident_user=ident_user)
    decoder = MorseDecoder()
    player: AudioPlayer | None = None

    scan_freqs_hz: list[int] = []
    scan_index = 0
    step_hz: int | None = None
    if scan_range is not None and str(scan_range).strip() != "":
        raw = str(scan_range).strip()
        parts = raw.split("-", 1)
        a = float(parts[0].strip())
        b = float(parts[1].strip())
        lo = min(a, b)
        hi = max(a, b)
        step_hz = int(scan_step_hz)
        if step_hz <= 0:
            raise click.ClickException(f"无效的 scan_step_hz: {scan_step_hz}")
        lo_hz = int(round(float(lo) * 1_000_000.0))
        hi_hz = int(round(float(hi) * 1_000_000.0))
        n_max = 600
        f_hz = int(lo_hz)
        while f_hz <= int(hi_hz) and len(scan_freqs_hz) < n_max:
            scan_freqs_hz.append(int(f_hz))
            f_hz += int(step_hz)
        if not scan_freqs_hz:
            raise click.ClickException(f"扫描范围没有产生任何频点: {raw}")
        if float(scan_dwell_seconds) <= 0.0:
            raise click.ClickException(
                f"无效的 scan_dwell_seconds: {scan_dwell_seconds}"
            )

    await client.connect()
    await client.set_mode(mode)
    tuned_freq_hz = (
        int(scan_freqs_hz[0])
        if scan_freqs_hz
        else int(round(float(freq) * 1_000_000.0))
    )
    tuned_freq_mhz = float(tuned_freq_hz) / 1_000_000.0
    await client.set_frequency(tuned_freq_mhz)
    await client.set_bandwidth(bandwidth)
    await client.start_audio_stream()

    if play_audio:
        player = AudioPlayer(
            input_rate=decoder.sample_rate,
            gain=audio_gain,
        )
        player.start()

    start = time.monotonic()
    last_print = start
    chunks = 0
    rms_sum = 0.0
    rms_n = 0
    timeouts = 0
    decoded_lines = 0
    scan_next_tune_at = start + float(scan_dwell_seconds)
    per_freq: dict[int, tuple[float, int, int]] = {}

    try:
        while time.monotonic() - start < float(seconds):
            if scan_freqs_hz and step_hz is not None:
                now_mono = time.monotonic()
                if now_mono >= scan_next_tune_at:
                    scan_index = (scan_index + 1) % len(scan_freqs_hz)
                    tuned_freq_hz = int(scan_freqs_hz[scan_index])
                    tuned_freq_mhz = float(tuned_freq_hz) / 1_000_000.0
                    try:
                        await client.set_frequency(tuned_freq_mhz)
                        console.print(f"[dim]scan freq={tuned_freq_mhz:.6f} MHz[/dim]")
                        if player is not None:
                            player.clear()
                    except Exception:
                        await asyncio.sleep(0.05)
                        break
                    scan_next_tune_at = now_mono + float(scan_dwell_seconds)

            audio_data = await client.get_audio_chunk(timeout_seconds=0.5)
            if audio_data is None:
                timeouts += 1
                if not client.connected:
                    await asyncio.sleep(0.05)
                    break
                if client.get_last_audio_age_seconds() >= 12.0:
                    await asyncio.sleep(0.05)
                    break
                await asyncio.sleep(0.01)
                continue

            chunks += 1
            if player is not None:
                player.feed(audio_data)

            rms: float | None = None
            if audio_data.size:
                rms = float(np.sqrt(np.mean(audio_data * audio_data)))
                rms_sum += float(rms)
                rms_n += 1
            decoded_text, confidence = decoder.decode(audio_data)
            decoded_hit = 1 if (decoded_text and confidence >= 0.7) else 0
            decoded_lines += decoded_hit

            if rms is not None:
                prev = per_freq.get(tuned_freq_hz)
                if prev is None:
                    per_freq[tuned_freq_hz] = (float(rms), 1, int(decoded_hit))
                else:
                    s, n, d = prev
                    per_freq[tuned_freq_hz] = (
                        float(s + float(rms)),
                        int(n + 1),
                        int(d + int(decoded_hit)),
                    )

            now = time.monotonic()
            if now - last_print >= 15.0:
                avg_rms = (rms_sum / rms_n) if rms_n else 0.0
                console.print(
                    f"[{now - start:5.1f}s] "
                    f"freq={tuned_freq_mhz:.6f} "
                    f"chunks={chunks} "
                    f"avg_rms={avg_rms:.4f} "
                    f"queue={client.get_audio_queue_size()} "
                    f"audio_age={client.get_last_audio_age_seconds():.2f}s "
                    f"playback_ms={(player.buffered_ms() if player else 0.0):.1f} "
                    f"decoded_lines={decoded_lines} "
                    f"timeouts={timeouts}"
                )
                last_print = now
    finally:
        await client.disconnect()
        if player is not None:
            player.stop()

    avg_rms = (rms_sum / rms_n) if rms_n else 0.0
    best_freq_lines: list[str] = []
    if per_freq:
        ranked = sorted(
            per_freq.items(),
            key=lambda kv: (
                -int(kv[1][2]),
                -(float(kv[1][0]) / max(1, int(kv[1][1]))),
                float(kv[0]),
            ),
        )
        for f_hz, (s, n, d) in ranked[:8]:
            avg = float(s) / max(1, int(n))
            f_mhz = float(int(f_hz)) / 1_000_000.0
            best_freq_lines.append(
                f"{f_mhz:.6f} MHz  decoded={int(d)}  " f"avg_rms={avg:.4f}"
            )
    console.print(
        Panel(
            "\n".join(
                [
                    f"服务器: {best.server}",
                    f"时长: {seconds:.1f}s",
                    f"采样块: {chunks}",
                    f"平均RMS: {avg_rms:.4f}",
                    f"高置信度解码行数: {decoded_lines}",
                    f"超时次数: {timeouts}",
                    *best_freq_lines,
                ]
            ),
            title="Listen 结果",
            border_style="green",
        )
    )


async def dx_hotlisten_mode(
    *,
    servers: tuple[str, ...],
    password: str,
    ident_user: str | None,
    bandwidth: int,
    play_audio: bool,
    audio_gain: float,
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    precheck_concurrency: int,
    precheck_timeout: float,
    precheck_verify_http: bool,
    precheck_fetch_status: bool,
    learn: bool,
    max_store: int,
    dx_call: str | None,
    dx_call_strict: bool,
    dx_call_relax_after: int,
    band: str | None,
    modes: str,
    spots_limit: int,
    poll_seconds: float,
    print_spots: bool,
    print_spots_interval: float,
    max_freqs: int,
    dwell_seconds: float,
    total_seconds: float,
    min_confidence: float,
    save_hits: bool,
    save_dir: str,
    save_min_hits: int,
    save_cooldown_seconds: float,
    save_max_files: int,
    auto_switch: bool,
) -> None:
    registry: KiwiSourceRegistry | None = None
    candidates: list[str] = []
    best: KiwiReachabilityResult | None = None
    ok_servers: list[str] = []
    try:
        if with_registry or learn:
            try:
                registry = KiwiSourceRegistry()
            except Exception:
                registry = None
        if with_registry and registry is not None:
            candidates.extend(registry.pick_servers(target=registry_target))
        if with_default_servers:
            candidates.extend(_default_server_candidates())
        candidates.extend(list(servers))

        seen: set[str] = set()
        server_candidates: list[str] = []
        for s in candidates:
            text = str(s).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            server_candidates.append(text)

        if not server_candidates:
            raise click.ClickException("没有可用的候选电台")

        scan_results = await scan_kiwi_reachability(
            server_candidates,
            concurrency=precheck_concurrency,
            timeout_seconds=precheck_timeout,
            verify_http=precheck_verify_http,
            fetch_status=precheck_fetch_status,
        )
        if learn and registry is not None:
            try:
                registry.record_scans(scan_results, max_total=max_store)
            except Exception as e:
                console.print(
                    f"[dim]注册表写入失败，已跳过学习：{type(e).__name__}[/dim]"
                )

        ok = []
        for r in scan_results:
            if not r.tcp_ok:
                continue
            if (
                precheck_fetch_status
                and r.status_ok
                and r.users is not None
                and r.users_max is not None
                and int(r.users) >= int(r.users_max)
            ):
                continue
            ok.append(r)
        if not ok:
            ok = [r for r in scan_results if r.tcp_ok]
        if not ok:
            raise click.ClickException("候选电台全部不可达")

        ok.sort(
            key=lambda r: (
                r.latency_ms is None,
                float(r.latency_ms or 10_000.0),
                r.server,
            )
        )
        best = ok[0]
        ok_servers = [r.server for r in ok]

        users_text = "?"
        if best.users is not None and best.users_max is not None:
            users_text = f"{best.users}/{best.users_max}"
        latency_text = "?"
        if best.latency_ms is not None:
            latency_text = f"{best.latency_ms:.1f}"
        console.print(
            Panel(
                "\n".join(
                    [
                        f"候选数: {len(server_candidates)}",
                        f"选择: {best.server}",
                        f"延迟(ms): {latency_text}",
                        f"用户数: {users_text}",
                        "模式: CW",
                        f"带宽: {bandwidth} Hz",
                        f"DX Call: {str(dx_call).strip() if dx_call else '-'}",
                        f"Band: {str(band).strip() if band else '-'}",
                        f"Spot modes: {str(modes).strip()}",
                        f"poll: {poll_seconds:.1f}s  max_freqs={int(max_freqs)}",
                        f"dwell: {dwell_seconds:.1f}s  total: {total_seconds:.1f}s",
                        f"min_conf: {min_confidence:.2f}",
                        f"save_hits: {'是' if save_hits else '否'}",
                        f"save_dir: {save_dir}",
                        f"auto_switch: {'是' if auto_switch else '否'}",
                        f"播放: {'是' if play_audio else '否'}",
                    ]
                ),
                title="Hotlisten (DXSummit) 计划",
                border_style="cyan",
            )
        )
    finally:
        if registry is not None:
            registry.close()

    if best is None:
        raise click.ClickException("未能选择可用电台")
    if not ok_servers:
        ok_servers = [best.server]

    sample_rate_in = int(load_config().morse_decoder.sample_rate)
    player: AudioPlayer | None = None
    client: KiwiSDRClient | None = None
    current_server = best.server
    server_index = 0
    try:
        server_fail_until: dict[str, float] = {}
        server_cooldown_seconds = float(load_config().kiwi_sdr.server_cooldown_seconds)

        async def connect_to_server(server: str) -> KiwiSDRClient:
            c = KiwiSDRClient(server, password=password, ident_user=ident_user)
            await c.connect()
            await c.set_mode("cw")
            await c.set_bandwidth(bandwidth)
            await c.start_audio_stream()
            return c

        async def switch_server(*, reason: str) -> None:
            nonlocal client, current_server, server_index
            if not auto_switch:
                return
            n = len(ok_servers)
            if n <= 1:
                return
            old = current_server
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                client = None
            if player is not None:
                player.clear()

            server_fail_until[old] = time.monotonic() + server_cooldown_seconds
            start_index = (server_index + 1) % n
            last_error: str | None = None
            for i in range(n):
                idx = (start_index + i) % n
                cand = ok_servers[idx]
                if time.monotonic() < server_fail_until.get(cand, 0.0):
                    continue
                try:
                    client = await connect_to_server(cand)
                    current_server = cand
                    server_index = idx
                    console.print(
                        f"[dim]server switch: {old} -> {cand} ({reason})[/dim]"
                    )
                    return
                except Exception as e:
                    last_error = str(e)
                    server_fail_until[cand] = time.monotonic() + server_cooldown_seconds
                    continue
            console.print(
                f"[dim]server switch failed ({reason}): {last_error or 'unknown'}[/dim]"
            )

        connected = False
        for idx, cand in enumerate(ok_servers):
            if time.monotonic() < server_fail_until.get(cand, 0.0):
                continue
            try:
                client = await connect_to_server(cand)
                current_server = cand
                server_index = idx
                connected = True
                break
            except Exception:
                server_fail_until[cand] = time.monotonic() + server_cooldown_seconds
                continue
        if not connected or client is None:
            raise click.ClickException("连接失败：没有可用的 KiwiSDR 电台")

        if play_audio:
            player = AudioPlayer(
                input_rate=sample_rate_in,
                gain=audio_gain,
            )
            player.start()

        start = time.monotonic()
        next_poll_at = 0.0
        freq_queue: deque[int] = deque()
        spot_by_hz: dict[int, Any] = {}
        poll_errors = 0
        empty_polls = 0
        dx_call_text = str(dx_call).strip() if dx_call is not None else ""
        effective_dx_call: str | None = dx_call_text or None
        last_spots_print_at = 0.0
        saved_count = 0
        saved_until_by_hz: dict[int, float] = {}

        while True:
            now = time.monotonic()
            if now - start >= float(total_seconds):
                break

            if (not freq_queue) or now >= float(next_poll_at):
                try:
                    spots = await fetch_dxsummit_spots(
                        dx_call=effective_dx_call,
                        band=band,
                        modes=str(modes).strip(),
                        limit=int(spots_limit),
                        timeout_seconds=8.0,
                        user_agent="EchoFist",
                    )
                    if bool(print_spots) and (
                        time.monotonic() - float(last_spots_print_at)
                    ) >= float(print_spots_interval):
                        head = spots[: min(8, len(spots))]
                        if head:
                            console.print(
                                f"[dim]dxsummit refresh: n={len(spots)} "
                                f"dx={effective_dx_call or '-'} band={band or '-'} "
                                f"modes={modes}[/dim]"
                            )
                            for s in head:
                                info = str(getattr(s, "info", "") or "").strip()
                                info = info[:60] + ("…" if len(info) > 60 else "")
                                console.print(
                                    f"[dim]- {s.utc_hhmm} {s.frequency_mhz:9.4f} "
                                    f"{s.dx_call:>10} {info}[/dim]"
                                )
                        last_spots_print_at = time.monotonic()
                    freqs_mhz = pick_frequency_candidates_mhz(
                        spots,
                        max_freqs=int(max_freqs),
                    )
                    if freqs_mhz:
                        freq_queue.clear()
                        spot_by_hz.clear()
                        for s in spots:
                            hz = int(round(float(s.frequency_mhz) * 1_000_000.0))
                            if hz not in spot_by_hz:
                                spot_by_hz[hz] = s
                        for f_mhz in freqs_mhz:
                            hz = int(round(float(f_mhz) * 1_000_000.0))
                            freq_queue.append(int(hz))
                    if not freq_queue:
                        empty_polls += 1
                        if (
                            (not dx_call_strict)
                            and effective_dx_call is not None
                            and int(empty_polls) >= int(max(1, dx_call_relax_after))
                        ):
                            console.print(
                                "[dim]dxsummit: 目标呼号暂无 spots，已自动放宽为全量热点[/dim]"
                            )
                            effective_dx_call = None
                            empty_polls = 0
                        console.print(
                            f"[dim]dxsummit: 暂无可用 spots（dx={effective_dx_call or '-'} "
                            f"band={band or '-'} modes={modes})[/dim]"
                        )
                    poll_errors = 0
                except DxSummitError as e:
                    poll_errors += 1
                    console.print(f"[dim]dxsummit: {e}[/dim]")
                except Exception as e:
                    poll_errors += 1
                    console.print(f"[dim]dxsummit: {type(e).__name__}: {e}[/dim]")

                backoff = float(poll_seconds)
                if poll_errors >= 3:
                    backoff = max(backoff, 40.0)
                next_poll_at = time.monotonic() + backoff

                if not freq_queue:
                    if client is not None:
                        client.drain_audio_chunks(max_chunks=256)
                    await asyncio.sleep(0.8)
                    continue

            tuned_hz = int(freq_queue.popleft())
            tuned_mhz = float(tuned_hz) / 1_000_000.0
            try:
                if client is None or not client.connected:
                    await switch_server(reason="disconnected")
                    if client is None or not client.connected:
                        await asyncio.sleep(0.4)
                        continue
                await client.set_frequency(float(tuned_mhz))
                if player is not None:
                    player.clear()
            except Exception as e:
                console.print(f"[dim]tune failed: {tuned_mhz:.6f} ({e})[/dim]")
                await switch_server(reason="tune failed")
                await asyncio.sleep(0.2)
                continue

            warm_until = time.monotonic() + 0.45
            while time.monotonic() < warm_until:
                if client is None:
                    break
                _ = await client.get_audio_chunk(timeout_seconds=0.05)
                await asyncio.sleep(0)

            dwell_start = time.monotonic()
            dwell_deadline = dwell_start + float(dwell_seconds)
            chunks = 0
            timeouts = 0
            decoded_hits = 0
            max_conf = 0.0
            pieces: list[str] = []
            record_chunks: list[np.ndarray] = []
            decoder = GgMorseStreamDecoder(
                sample_rate_in=sample_rate_in,
                history_s=3.0,
                wpm_min=12,
                wpm_max=40,
                coarse_wpm_step=5,
                min_on_dits=0.4,
                min_off_dits=0.25,
                emit_cost_gate=0.35,
                full_search_period_frames=4,
                tracking_level_delta=10,
            )

            while (
                time.monotonic() < dwell_deadline
                and time.monotonic() - start < float(total_seconds)
            ):
                if client is None:
                    break
                if not client.connected:
                    await switch_server(reason="disconnected")
                    break
                audio_data = await client.get_audio_chunk(timeout_seconds=0.5)
                if audio_data is None:
                    timeouts += 1
                    if not client.connected:
                        await switch_server(reason="disconnected")
                        break
                    if client.get_last_audio_age_seconds() >= 12.0:
                        await switch_server(reason="audio stalled")
                        break
                    await asyncio.sleep(0.01)
                    continue

                drained = client.drain_audio_chunks(max_chunks=64)
                if drained:
                    drained.insert(0, audio_data)
                    audio_data = drained[-1]
                else:
                    drained = [audio_data]

                if player is not None:
                    for chunk in drained:
                        player.feed(chunk)

                if save_hits:
                    record_chunks.extend(drained)

                chunks += len(drained)
                for chunk in drained:
                    res = decoder.feed(chunk)
                    if str(res.text).strip():
                        pieces.append(str(res.text))
                        max_conf = max(float(max_conf), float(res.confidence))
                    if str(res.text).strip() and float(res.confidence) >= float(
                        min_confidence
                    ):
                        decoded_hits += 1

                await asyncio.sleep(0)

            tail = decoder.flush(tail_s=0.6)
            if str(tail.text).strip():
                pieces.append(str(tail.text))
                max_conf = max(float(max_conf), float(tail.confidence))
                if float(tail.confidence) >= float(min_confidence):
                    decoded_hits += 1

            spot = spot_by_hz.get(tuned_hz)
            spot_prefix = "-"
            spot_info = "-"
            spot_time = "-"
            if spot is not None:
                spot_time = str(getattr(spot, "utc_hhmm", "-") or "-")
                spot_prefix = str(getattr(spot, "dx_call", "-") or "-")
                raw_info = str(getattr(spot, "info", "-") or "-").strip()
                spot_info = raw_info[:48] + ("…" if len(raw_info) > 48 else "")

            text = " ".join(" ".join(pieces).split())
            text_snip = text[:80] + ("…" if len(text) > 80 else "")
            elapsed = time.monotonic() - start
            console.print(
                f"[{elapsed:6.1f}s] {spot_time} "
                f"{tuned_mhz:9.6f}MHz "
                f"server={current_server} "
                f"dx={spot_prefix:>10} "
                f"hits={decoded_hits:>3} "
                f"conf={max_conf:>4.2f} "
                f"chunks={chunks:>4} "
                f"to={timeouts:>2} "
                f"info={spot_info} "
                f"text={text_snip}"
            )

            if (
                save_hits
                and saved_count < int(save_max_files)
                and decoded_hits >= int(save_min_hits)
                and max_conf >= float(min_confidence)
                and record_chunks
            ):
                now = time.monotonic()
                if now >= float(saved_until_by_hz.get(tuned_hz, 0.0)):
                    import datetime
                    import json
                    from pathlib import Path

                    from echofist.core.audio_io import write_wav_pcm16_mono

                    safe_server = current_server.replace(":", "_").replace("/", "_")
                    safe_dx = str(spot_prefix).strip().replace("/", "_") or "-"
                    out_dir = Path(str(save_dir))
                    out_dir.mkdir(parents=True, exist_ok=True)
                    ts = datetime.datetime.now(datetime.timezone.utc).strftime(
                        "%Y%m%dT%H%M%SZ"
                    )
                    out_name = (
                        f"hotlisten_{ts}_{safe_server}_{tuned_mhz:0.6f}MHz_"
                        f"dx_{safe_dx}.wav"
                    )
                    samples = np.concatenate(record_chunks).astype(
                        np.float32,
                        copy=False,
                    )
                    wav_path = write_wav_pcm16_mono(
                        out_dir / out_name,
                        samples=samples,
                        sample_rate=int(sample_rate_in),
                    )
                    meta = {
                        "ts_utc": ts,
                        "server": current_server,
                        "frequency_mhz": float(tuned_mhz),
                        "dx": spot_prefix,
                        "info": spot_info,
                        "hits": int(decoded_hits),
                        "max_conf": float(max_conf),
                        "chunks": int(chunks),
                        "timeouts": int(timeouts),
                        "text": text,
                        "wav": str(wav_path),
                    }
                    with (out_dir / "hotlisten_hits.jsonl").open(
                        "a", encoding="utf-8"
                    ) as f:
                        f.write(json.dumps(meta, ensure_ascii=False) + "\n")
                    saved_count += 1
                    saved_until_by_hz[tuned_hz] = now + float(save_cooldown_seconds)
                    console.print(f"[dim]saved: {wav_path}[/dim]")
                    if saved_count >= int(save_max_files):
                        console.print("[dim]已保存达到上限，结束本次 hotlisten[/dim]")
                        break

    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        if player is not None:
            player.stop()


async def qso_mode(
    server: str,
    freq: float,
    callsign: str | None = None,
    auto_suggest: bool = False,
    password: str = "",
    play_audio: bool = False,
    audio_gain: float = 0.4,
) -> None:
    """QSO模式"""
    localizer = get_ui_localizer(load_config().ui.language)[0]
    t = localizer.t

    console.print(f'[green]{t("qso.start")}[/green]')
    console.print(t("qso.server", server=server))
    console.print(t("qso.freq", freq=freq))
    if callsign:
        console.print(t("qso.callsign", callsign=callsign))
    console.print()

    # 创建状态机
    state_machine = QSOStateMachine(callsign=callsign)
    client = KiwiSDRClient(server, password=password, ident_user=callsign)
    decoder = MorseDecoder()
    player: AudioPlayer | None = None

    try:
        # 连接服务器
        await client.connect()
        console.print(f'[green]{t("monitor.connect_ok")}[/green]')

        # 设置频率
        await client.set_frequency(freq)
        await client.set_mode("cw")

        # 启动音频流
        await client.start_audio_stream()

        if play_audio:
            player = AudioPlayer(
                input_rate=decoder.sample_rate,
                gain=audio_gain,
            )
            player.start()

        console.print(f'[cyan]{t("qso.waiting_cw")}[/cyan]')
        console.print(t("common.press_ctrl_c_stop"))
        console.print()

        while True:
            # 获取音频数据
            audio_data = await client.get_audio_chunk()
            if audio_data is None:
                await asyncio.sleep(0.1)
                continue
            drained = client.drain_audio_chunks(max_chunks=8)
            if drained:
                drained.insert(0, audio_data)
                audio_data = drained[-1]
            else:
                drained = [audio_data]

            if player is not None:
                for chunk in drained:
                    player.feed(chunk)

            # 解码摩尔斯电码
            decoded_text, confidence = decoder.decode(audio_data)

            if decoded_text and confidence > 0.7:
                # 处理解码文本
                state_machine.process_text(decoded_text)

                # 显示当前状态
                console.print(f"[dim]{decoded_text}[/dim]")

                # 检查是否需要应答
                if auto_suggest and state_machine.has_suggestion():
                    suggestion = state_machine.get_suggestion()
                    console.print(t("qso.suggestion", suggestion=suggestion))

                    # 这里可以添加自动发报逻辑
                    # await client.send_cw(suggestion)

            await asyncio.sleep(0.1)

    except KeyboardInterrupt:
        console.print(f'\n[yellow]{t("qso.stopping")}[/yellow]')
    except Exception as e:
        logger.error(t("qso.error", error=str(e)))
        console.print(f'[red]{t("monitor.error_prefix", error=str(e))}[/red]')
    finally:
        if client:
            disconnect_task = asyncio.create_task(client.disconnect())
            deadline = time.monotonic() + 3.2
            shown: set[str] = set()
            while True:
                for ev in client.drain_events():
                    if ev.name == "disconnecting" and ev.name not in shown:
                        shown.add(ev.name)
                        console.print(f'[dim]{t("monitor.disconnecting")}[/dim]')
                    if ev.name == "disconnected" and ev.name not in shown:
                        shown.add(ev.name)
                        console.print(f'[dim]{t("monitor.disconnected")}[/dim]')
                if disconnect_task.done():
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.05)
            try:
                await asyncio.wait_for(disconnect_task, timeout=0.1)
            except Exception:
                pass
        if player is not None:
            player.stop()


@click.group(invoke_without_command=True)
@click.version_option(version=__version__)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """EchoFist - AI辅助等幅电报（CW）通讯软件"""
    if ctx.invoked_subcommand is not None:
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        click.echo(ctx.get_help())
        return
    _run_single_entry()


@cli.command()
def version() -> None:
    """显示版本信息"""
    print_banner()


@cli.command("matrix-vision")
@click.option(
    "--seconds",
    "-t",
    type=float,
    default=30.0,
    show_default=True,
    help="预览时长（秒）；<=0 表示持续运行直到 Ctrl-C",
)
@click.option(
    "--fps",
    type=click.IntRange(5, 30),
    default=8,
    show_default=True,
    help="界面刷新率",
)
@click.option("--seed", type=int, default=None, help="随机种子（用于复现）")
@click.option(
    "--use-registry/--no-use-registry",
    default=True,
    show_default=True,
    help="是否尝试使用本地注册表内容作为结晶素材",
)
@click.option(
    "--rotate/--no-rotate",
    default=True,
    show_default=True,
    help="是否启用字符“旋转”仿真（仅视觉效果）",
)
@click.option(
    "--density",
    type=click.FloatRange(0.1, 1.0),
    default=0.35,
    show_default=True,
    help="字符密度（0.1 稀疏 - 1.0 密集）",
)
@click.option(
    "--col-gap",
    type=click.IntRange(0, 4),
    default=1,
    show_default=True,
    help="列间距（字符数）",
)
@click.option(
    "--gap-jitter",
    type=click.FloatRange(0.0, 1.0),
    default=0.6,
    show_default=True,
    help="列空隙抖动（0 无 - 1 强）",
)
@click.option(
    "--wav",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help="用 WAV 样本驱动流式解码，并用实时解码结果驱动画面变化（可选）",
)
@click.option(
    "--chunk-ms",
    type=float,
    default=40.0,
    show_default=True,
    help="喂给流式解码器的 chunk 大小（毫秒）",
)
@click.option(
    "--realtime/--no-realtime",
    default=True,
    show_default=True,
    help="是否按真实时间喂入 wav（更贴近在线流式体验）",
)
@click.option(
    "--stop-on-eof/--no-stop-on-eof",
    default=True,
    show_default=True,
    help="wav 播放结束后是否退出预览",
)
@click.option(
    "--play-audio/--no-play-audio",
    default=True,
    show_default=True,
    help="是否播放 wav 音频（需要 sounddevice + scipy）",
)
@click.option(
    "--audio-gain",
    type=float,
    default=0.4,
    show_default=True,
    help="播放音量增益 (0-2)",
)
@click.option(
    "--decode-max-cost",
    type=float,
    default=0.9,
    show_default=True,
    help="流式解码出字的最大 cost（越大越容易出字，也越可能不稳定）",
)
@click.option(
    "--decode-freq-hz",
    type=float,
    default=None,
    help="锁定解码音调频率（Hz，建议 300-900）；不填则自动估计",
)
@click.option(
    "--decode-wpm",
    type=float,
    default=None,
    help="锁定解码速度（WPM，建议 12-40）；不填则自动估计",
)
@click.option(
    "--decode-freq-min-hz",
    type=float,
    default=200.0,
    show_default=True,
    help="自动估计音调频率的最小值（Hz）",
)
@click.option(
    "--decode-freq-max-hz",
    type=float,
    default=1200.0,
    show_default=True,
    help="自动估计音调频率的最大值（Hz）",
)
@click.option(
    "--calibrate/--no-calibrate",
    default=True,
    show_default=True,
    help="是否用 wav 前几秒做一次离线校准（用于锁定 pitch/wpm，提升稳定性）",
)
@click.option(
    "--calibrate-seconds",
    type=float,
    default=6.0,
    show_default=True,
    help="离线校准使用的音频时长（秒）",
)
def matrix_vision(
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
    """矩阵雨风格的 TUI 视觉预览（不影响任何业务逻辑）"""
    print_banner()
    from echofist.ui.matrix_vision import run_matrix_vision

    if wav and play_audio:
        realtime = True

    run_matrix_vision(
        seconds=seconds,
        fps=fps,
        seed=seed,
        use_registry=use_registry,
        rotate=rotate,
        density=density,
        col_gap=col_gap,
        gap_jitter=gap_jitter,
        wav=wav,
        chunk_ms=chunk_ms,
        realtime=realtime,
        stop_on_eof=stop_on_eof,
        play_audio=play_audio,
        audio_gain=audio_gain,
        decode_max_cost=decode_max_cost,
        decode_freq_hz=decode_freq_hz,
        decode_wpm=decode_wpm,
        decode_freq_min_hz=decode_freq_min_hz,
        decode_freq_max_hz=decode_freq_max_hz,
        calibrate=calibrate,
        calibrate_seconds=calibrate_seconds,
    )


@cli.command("stream-decode-wav")
@click.option(
    "--wav",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    required=True,
    help="WAV 路径（mono + 16-bit PCM）",
)
@click.option(
    "--chunk-ms",
    type=float,
    default=40.0,
    show_default=True,
    help="喂给流式解码器的 chunk 大小（毫秒）",
)
@click.option(
    "--realtime/--no-realtime",
    default=False,
    show_default=True,
    help="是否按真实时间喂入 wav（更贴近在线流式体验）",
)
@click.option(
    "--play-audio/--no-play-audio",
    default=False,
    show_default=True,
    help="是否播放 wav 音频（需要 sounddevice + scipy）",
)
@click.option(
    "--audio-gain",
    type=float,
    default=0.4,
    show_default=True,
    help="播放音量增益 (0-2)",
)
@click.option(
    "--decode-max-cost",
    type=float,
    default=0.45,
    show_default=True,
    help="流式解码出字的最大 cost（越大越容易出字，也越可能不稳定）",
)
@click.option(
    "--decode-freq-hz",
    type=float,
    default=None,
    help="锁定解码音调频率（Hz，建议 300-900）；不填则自动估计",
)
@click.option(
    "--decode-wpm",
    type=float,
    default=None,
    help="锁定解码速度（WPM，建议 12-40）；不填则自动估计",
)
@click.option(
    "--decode-freq-min-hz",
    type=float,
    default=200.0,
    show_default=True,
    help="自动估计音调频率的最小值（Hz）",
)
@click.option(
    "--decode-freq-max-hz",
    type=float,
    default=1200.0,
    show_default=True,
    help="自动估计音调频率的最大值（Hz）",
)
@click.option(
    "--calibrate/--no-calibrate",
    default=True,
    show_default=True,
    help="是否用 wav 前几秒做一次离线校准（用于锁定 pitch/wpm，提升稳定性）",
)
@click.option(
    "--calibrate-seconds",
    type=float,
    default=12.0,
    show_default=True,
    help="离线校准使用的音频时长（秒）",
)
def stream_decode_wav(
    wav: str,
    chunk_ms: float,
    realtime: bool,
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
    """用流式解码器复跑 WAV，并在终端打印实时解码结果（不进入 TUI）。"""
    from echofist.core.audio_io import read_wav_pcm16_mono
    from echofist.core.morse_decoder import GgMorseStreamDecoder, gg_decode_mono

    print_banner()

    def normalize_piece(raw: str) -> str:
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

    sr, samples = read_wav_pcm16_mono(wav)
    sr_i = int(sr)
    if sr_i <= 0:
        raise click.ClickException(f"无效采样率: {sr}")
    if samples.size == 0:
        raise click.ClickException("wav 为空")

    chunk_n = int(round(float(chunk_ms) / 1000.0 * float(sr_i)))
    chunk_n = max(1, int(chunk_n))
    chunk_s = float(chunk_n) / float(sr_i)

    locked_pitch_hz = float(decode_freq_hz) if decode_freq_hz is not None else -1.0
    locked_wpm = float(decode_wpm) if decode_wpm is not None else -1.0

    cal_summary = ""
    if bool(calibrate) and (locked_pitch_hz <= 0.0 or locked_wpm <= 0.0):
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
        cal_text = " ".join(str(cal.text).split())
        cal_summary = (
            f"cal pitch={cal.pitch_hz:.0f}Hz wpm={cal.speed_wpm:.0f} "
            f"cost={cal.cost:.2f} text={cal_text[:16]!r}"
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

    player: AudioPlayer | None = None
    if bool(play_audio):
        realtime = True
        try:
            player = AudioPlayer(
                input_rate=sr_i,
                gain=float(audio_gain),
            )
            player.start()
        except ImportError as e:
            console.print(f"[dim]音频播放不可用：{e}[/dim]")
            player = None

    lock_badge = ""
    if locked_pitch_hz > 0.0:
        lock_badge += f" lock={locked_pitch_hz:.0f}Hz"
    if locked_wpm > 0.0:
        lock_badge += f" {locked_wpm:.0f}wpm"

    if cal_summary:
        console.print(f"[dim]{cal_summary}[/dim]")
    if lock_badge.strip():
        console.print(f"[dim]{lock_badge.strip()}[/dim]")

    started_at = time.monotonic()
    fed_s = 0.0
    window = ""
    emit_events = 0
    emit_windows = 0

    try:
        for i in range(0, int(samples.size), int(chunk_n)):
            now = time.monotonic()
            if bool(realtime):
                target = started_at + fed_s
                delay = target - now
                if delay > 0:
                    time.sleep(min(0.25, float(delay)))

            chunk = samples[i : i + int(chunk_n)]
            if chunk.size == 0:
                break
            fed_s += chunk_s

            if player is not None:
                player.feed(chunk)

            res = decoder.feed(chunk)
            text = normalize_piece(str(res.text))
            if text:
                emit_events += 1
                window += text
                while len(window) >= 32:
                    emit_windows += 1
                    head = window[:32]
                    t_s = float(i) / float(sr_i)
                    click.echo(f"{t_s:7.1f}s emit={emit_windows} rx={head!r}")
                    window = window[32:]

        tail = decoder.flush(tail_s=0.6)
        tail_text = normalize_piece(str(tail.text))
        if tail_text:
            emit_events += 1
            window += tail_text
            while len(window) >= 32:
                emit_windows += 1
                head = window[:32]
                click.echo(f"{fed_s:7.1f}s emit={emit_windows} rx={head!r}")
                window = window[32:]
    finally:
        if player is not None:
            player.stop()

    ratio = emit_events / max(1.0, float(fed_s))
    click.echo(
        f"done: seconds={fed_s:.2f} events={emit_events} windows={emit_windows} "
        f"rate={ratio:.2f}/s"
    )


@cli.command()
@click.option("--callsign", "-c", default=None, help="您的呼号")
@click.option("--email", "-e", default=None, help="您的邮箱")
@click.option("--locator", "-l", default=None, help="您的网格定位（可选）")
@click.option("--new-key/--no-new-key", default=True, help="生成新的本地API密钥")
def register(
    callsign: str | None,
    email: str | None,
    locator: str | None,
    new_key: bool,
) -> None:
    """注册本地用户信息并写入配置文件"""
    from echofist.config import generate_api_key_record, get_config_path, update_config

    config = load_config()

    resolved_callsign = (
        callsign
        or click.prompt(
            "呼号",
            default=config.qso.default_callsign or "",
        ).strip()
    )
    resolved_email = (
        email
        or click.prompt(
            "邮箱",
            default=config.qso.operator_email or "",
        ).strip()
    )
    resolved_locator = locator
    if resolved_locator is None:
        resolved_locator = click.prompt(
            "网格定位（可选）",
            default=config.qso.default_locator or "",
            show_default=bool(config.qso.default_locator),
        ).strip()

    updates: dict[str, Any] = {
        "qso": {
            "default_callsign": resolved_callsign or None,
            "operator_email": resolved_email or None,
            "default_locator": resolved_locator or None,
        }
    }

    api_key: str | None = None
    if new_key:
        api_key, salt_b64, digest_b64 = generate_api_key_record()
        updates["security"] = {
            "api_key_salt_b64": salt_b64,
            "api_key_hash_b64": digest_b64,
        }

    update_config(updates)

    path = get_config_path()
    console.print(Panel(f"已写入配置文件：{path}", border_style="green"))
    if api_key:
        console.print(
            Panel(
                f"本地API密钥（仅显示一次）：\n{api_key}",
                border_style="yellow",
            )
        )


@cli.group("ip2geo")
def ip2geo() -> None:
    """IP 地理位置：离线 IPv4 → 国家/城市（DB-IP Lite CSV → SQLite）"""


@ip2geo.command("about")
def ip2geo_about() -> None:
    """显示数据来源与归因信息"""
    from echofist.core.ip2geo_database import dbip_attribution_text

    console.print(
        Panel(
            "\n".join(
                [
                    dbip_attribution_text(),
                    "DB-IP Lite 数据集采用 CC BY 4.0 许可发布。",
                    "在任何展示/使用查询结果的界面中必须进行归因。",
                ]
            ),
            title="归因（必须）",
            border_style="yellow",
        )
    )


@ip2geo.command("build")
@click.option(
    "--csv",
    "csv_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="DB-IP Lite CSV 文件路径（建议使用 ip-to-city-lite CSV）",
)
@click.option(
    "--db",
    "db_path",
    type=click.Path(exists=False, dir_okay=False, path_type=Path),
    default=None,
    help="SQLite 输出路径（默认写入配置目录）",
)
@click.option(
    "--source",
    default="dbip-lite",
    show_default=True,
    help="数据源标识（用于多数据源共存/替换）",
)
@click.option(
    "--replace/--append",
    default=True,
    show_default=True,
    help="是否替换同一 source 的旧数据",
)
def ip2geo_build(
    csv_path: Path,
    db_path: Path | None,
    source: str,
    replace: bool,
) -> None:
    """从 DB-IP Lite CSV 构建本地 SQLite 索引库"""
    from echofist.core.ip2geo_database import Ip2GeoDatabase, dbip_attribution_text

    db = Ip2GeoDatabase(path=db_path)
    try:
        used_db_path = db.path
        from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

        inserted = 0
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TextColumn("rows={task.completed}"),
            TimeElapsedColumn(),
            transient=False,
        ) as progress:
            task_id = progress.add_task("导入 SQLite", total=None)

            def _on_import_progress(total_rows: int) -> None:
                nonlocal inserted
                inserted = int(total_rows)
                progress.update(task_id, completed=int(total_rows))

            inserted = db.import_dbip_csv(
                csv_path=csv_path,
                source=str(source),
                replace=bool(replace),
                progress_callback=_on_import_progress,
            )
        stats = db.stats()
    finally:
        db.close()

    console.print(
        Panel(
            "\n".join(
                [
                    f"CSV: {csv_path}",
                    f"DB: {used_db_path}",
                    f"source: {source}",
                    f"导入行数: {inserted}",
                    f"库内总行数: {stats['rows']}",
                    dbip_attribution_text(),
                ]
            ),
            title="ip2geo 构建完成",
            border_style="green",
        )
    )


@ip2geo.command("fetch")
@click.option(
    "--out-dir",
    type=click.Path(exists=False, file_okay=False, dir_okay=True, path_type=Path),
    default=Path(".cache"),
    show_default=True,
    help="下载文件保存目录（建议放 .cache/）",
)
@click.option(
    "--overwrite/--no-overwrite",
    default=False,
    show_default=True,
    help="目标文件存在时是否覆盖",
)
@click.option(
    "--build/--no-build",
    default=True,
    show_default=True,
    help="下载后是否自动导入 SQLite（--no-build 仅用于调试）",
)
@click.option(
    "--keep-download/--delete-download",
    default=False,
    show_default=True,
    help="导入成功后是否保留下载文件（默认删除以节省磁盘）",
)
@click.option(
    "--db",
    "db_path",
    type=click.Path(exists=False, dir_okay=False, path_type=Path),
    default=Path(".cache/ip2geo.sqlite3"),
    show_default=True,
    help="SQLite 输出路径",
)
@click.option(
    "--source",
    default="dbip-city-lite",
    show_default=True,
    help="数据源标识（用于多数据源共存/替换）",
)
@click.option(
    "--cleanup-days",
    type=click.IntRange(0, 3650),
    default=14,
    show_default=True,
    help="清理缓存目录中超过 N 天的残留下载/临时文件（0 表示不清理）",
)
@click.option(
    "--force/--no-force",
    default=False,
    show_default=True,
    help="忽略本地导入记录，强制重新下载并导入",
)
def ip2geo_fetch(
    out_dir: Path,
    overwrite: bool,
    build: bool,
    keep_download: bool,
    db_path: Path,
    source: str,
    cleanup_days: int,
    force: bool,
) -> None:
    """自动解析最新 DB-IP City Lite 下载链接并拉取到本地"""
    from echofist.core.ip2geo_database import (
        Ip2GeoDatabase,
        dbip_attribution_text,
        download_url_to_file,
        resolve_latest_dbip_city_lite_csv_gz_url,
    )

    url = resolve_latest_dbip_city_lite_csv_gz_url()
    file_name = str(url).rstrip("/").split("/")[-1]
    dest = Path(out_dir) / file_name

    out_dir.mkdir(parents=True, exist_ok=True)
    download_skipped = bool(dest.exists() and not overwrite)

    latest_url_key = f"ip2geo.{source}.latest_url"
    latest_file_key = f"ip2geo.{source}.latest_file_name"
    latest_import_ts_key = f"ip2geo.{source}.latest_import_ts"

    db_for_meta = Ip2GeoDatabase(path=db_path)
    try:
        prev_url = db_for_meta.get_meta(latest_url_key)
        prev_file = db_for_meta.get_meta(latest_file_key)
        prev_ts = db_for_meta.get_meta(latest_import_ts_key)
    finally:
        db_for_meta.close()

    if (not force) and prev_url == url and build:
        lines = [
            f"url: {url}",
            f"db: {db_path}",
            f"source: {source}",
            "状态: 已是最新，跳过下载/导入",
        ]
        if prev_file:
            lines.append(f"上次文件: {prev_file}")
        if prev_ts:
            lines.append(f"上次导入: {prev_ts}")
        lines.append(dbip_attribution_text())
        console.print(
            Panel(
                "\n".join(lines),
                title="ip2geo 已是最新",
                border_style="green",
            )
        )
        return

    t0 = time.perf_counter()
    with click.progressbar(
        length=1,
        label="下载 DB-IP City Lite",
        show_eta=True,
        show_percent=True,
        width=36,
    ) as bar:
        progress_state: dict[str, int | bool] = {
            "last": 0,
            "length_set": False,
        }

        def _on_download_progress(written: int, total: int | None) -> None:
            if total is not None and not bool(progress_state["length_set"]):
                bar.length = int(total)
                progress_state["length_set"] = True
            delta = int(written) - int(progress_state["last"])
            if delta > 0:
                bar.update(delta)
                progress_state["last"] = int(written)

        downloaded = download_url_to_file(
            url,
            dest_path=dest,
            overwrite=bool(overwrite),
            progress_callback=_on_download_progress,
        )
        if not bool(progress_state["length_set"]):
            bar.update(1)
    download_ms = (time.perf_counter() - t0) * 1000.0

    inserted = 0
    stats: dict[str, int] | None = None
    build_ms: float | None = None
    if build:
        db = Ip2GeoDatabase(path=db_path)
        try:
            t1 = time.perf_counter()
            from rich.progress import (
                Progress,
                SpinnerColumn,
                TextColumn,
                TimeElapsedColumn,
            )

            inserted = 0
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                TextColumn("rows={task.completed}"),
                TimeElapsedColumn(),
                transient=False,
            ) as progress:
                task_id = progress.add_task("导入 SQLite", total=None)

                def _on_import_progress(total_rows: int) -> None:
                    nonlocal inserted
                    inserted = int(total_rows)
                    progress.update(task_id, completed=int(total_rows))

                inserted = db.import_dbip_csv(
                    csv_path=downloaded,
                    source=str(source),
                    replace=True,
                    progress_callback=_on_import_progress,
                )
            build_ms = (time.perf_counter() - t1) * 1000.0
            stats = db.stats()
            db.set_meta(latest_url_key, url)
            db.set_meta(latest_file_key, file_name)
            db.set_meta(latest_import_ts_key, str(int(time.time())))
            db.record_import(
                source=str(source),
                url=str(url),
                file_name=str(file_name),
                rows=int(inserted),
                download_ms=float(download_ms),
                import_ms=None if build_ms is None else float(build_ms),
            )
        finally:
            db.close()

        if not keep_download:
            try:
                downloaded.unlink(missing_ok=True)
            except Exception:
                pass

    if cleanup_days > 0:
        deadline = time.time() - float(cleanup_days) * 86400.0
        for p in Path(out_dir).glob("*.part"):
            try:
                if p.stat().st_mtime < deadline:
                    p.unlink(missing_ok=True)
            except Exception:
                pass
        for p in Path(out_dir).glob("dbip-*-lite-*.csv.gz"):
            try:
                if p.stat().st_mtime < deadline:
                    p.unlink(missing_ok=True)
            except Exception:
                pass

    lines: list[str] = [
        f"url: {url}",
        f"file: {downloaded}",
        f"下载耗时: {download_ms:.1f} ms",
    ]
    if download_skipped:
        lines.append("下载: 已存在，跳过网络下载")
    if build:
        lines.extend(
            [
                f"db: {db_path}",
                f"source: {source}",
                f"导入行数: {inserted}",
                f"导入耗时: {0.0 if build_ms is None else build_ms:.1f} ms",
                f"库内总行数: {0 if stats is None else stats['rows']}",
            ]
        )
        if not keep_download:
            lines.append("下载文件: 已删除（导入成功后清理）")
    lines.append(dbip_attribution_text())
    console.print(
        Panel("\n".join(lines), title="ip2geo 拉取完成", border_style="green")
    )


@ip2geo.command("cache-clean")
@click.option(
    "--dir",
    "cache_dir",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    default=Path(".cache"),
    show_default=True,
    help="要清理的缓存目录",
)
@click.option(
    "--days",
    type=click.IntRange(0, 3650),
    default=14,
    show_default=True,
    help="删除超过 N 天的下载/临时文件（0 表示不清理）",
)
def ip2geo_cache_clean(cache_dir: Path, days: int) -> None:
    """清理 ip2geo 缓存目录中的残留下载/临时文件"""
    if days <= 0:
        console.print(Panel("days=0，未执行清理", border_style="yellow"))
        return

    deadline = time.time() - float(days) * 86400.0
    deleted = 0
    scanned = 0
    patterns = ["*.part", "dbip-*-lite-*.csv.gz", "dbip-*-lite-*.mmdb.gz"]
    for pat in patterns:
        for p in Path(cache_dir).glob(pat):
            scanned += 1
            try:
                if p.stat().st_mtime < deadline:
                    p.unlink(missing_ok=True)
                    deleted += 1
            except Exception:
                pass
    console.print(
        Panel(
            "\n".join([f"dir: {cache_dir}", f"扫描: {scanned}", f"删除: {deleted}"]),
            title="ip2geo 缓存清理完成",
            border_style="green",
        )
    )


@ip2geo.command("lookup")
@click.option("--ip", "ip_value", required=True, help="IPv4 地址，例如 8.8.8.8")
@click.option(
    "--db",
    "db_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="SQLite 路径（默认读取配置目录下的库）",
)
@click.option(
    "--source",
    default=None,
    help="限定查询的数据源标识（可选）",
)
def ip2geo_lookup(ip_value: str, db_path: Path | None, source: str | None) -> None:
    """查询 IPv4 对应的大致地理位置"""
    from echofist.core.ip2geo_database import Ip2GeoDatabase, dbip_attribution_text

    db = Ip2GeoDatabase(path=db_path)
    try:
        used_db_path = db.path
        started = time.perf_counter()
        rec = db.lookup_ipv4(ip_value, source=source)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    finally:
        db.close()

    if rec is None:
        console.print(
            Panel(
                "\n".join(
                    [f"IP: {ip_value}", "未命中（可能是私网/保留地址或库未覆盖）"]
                ),
                title="ip2geo 查询结果",
                border_style="red",
            )
        )
        return

    table = Table(title="ip2geo 查询结果")
    table.add_column("字段")
    table.add_column("值")
    table.add_row("IP", str(ip_value))
    table.add_row("范围", f"{rec.ip_from} - {rec.ip_to}")
    table.add_row("国家", f"{rec.country_name or ''} ({rec.country_code or ''})")
    table.add_row("地区", rec.region or "")
    table.add_row("城市", rec.city or "")
    table.add_row("纬度", "" if rec.latitude is None else f"{rec.latitude:.6f}")
    table.add_row("经度", "" if rec.longitude is None else f"{rec.longitude:.6f}")
    table.add_row("source", rec.source)
    table.add_row("updated_ts", str(rec.updated_ts))
    table.add_row("耗时", f"{elapsed_ms:.3f} ms")
    console.print(table)
    console.print(
        Panel(
            "\n".join([str(used_db_path), dbip_attribution_text()]),
            border_style="yellow",
        )
    )


@ip2geo.command("lookup-server")
@click.option(
    "--server",
    "servers",
    multiple=True,
    required=True,
    help="KiwiSDR 服务器（host:port）；host 可为 IPv4 或域名",
)
@click.option(
    "--db",
    "db_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=Path(".cache/ip2geo.sqlite3"),
    show_default=True,
    help="SQLite 路径（默认使用 .cache/ip2geo.sqlite3）",
)
@click.option(
    "--source",
    default="dbip-city-lite",
    show_default=True,
    help="限定查询的数据源标识（可选）",
)
def ip2geo_lookup_server(servers: tuple[str, ...], db_path: Path, source: str) -> None:
    """对 KiwiSDR 服务器进行 DNS 解析并查询离线地理位置（验收用）"""
    import socket

    from echofist.core.ip2geo_database import Ip2GeoDatabase, dbip_attribution_text

    table = Table(title="共享电台 IP → 城市/经纬度（离线库）")
    table.add_column("server")
    table.add_column("ipv4")
    table.add_column("region")
    table.add_column("city")
    table.add_column("lat,lon")
    table.add_column("dns(ms)")
    table.add_column("lookup(ms)")
    table.add_column("status")

    db = Ip2GeoDatabase(path=db_path)
    try:
        for s in servers:
            server = str(s).strip()
            host = server.split(":", 1)[0].strip()
            dns_ms: float | None = None
            lookup_ms: float | None = None
            ip: str | None = None
            status = ""

            t0 = time.perf_counter()
            try:
                socket.inet_aton(host)
                ip = host
            except OSError:
                try:
                    infos = socket.getaddrinfo(host, None, family=socket.AF_INET)
                    if infos:
                        ip = str(infos[0][4][0])
                except OSError as e:
                    status = f"dns_fail: {e}"
            dns_ms = (time.perf_counter() - t0) * 1000.0

            if ip is None:
                table.add_row(
                    server,
                    "",
                    "",
                    "",
                    "",
                    f"{dns_ms:.2f}",
                    "",
                    status or "no_ipv4",
                )
                continue

            t1 = time.perf_counter()
            rec = db.lookup_ipv4(ip, source=source)
            lookup_ms = (time.perf_counter() - t1) * 1000.0

            if rec is None:
                table.add_row(
                    server,
                    ip,
                    "",
                    "",
                    "",
                    f"{dns_ms:.2f}",
                    f"{lookup_ms:.3f}",
                    "miss",
                )
                continue

            latlon = ""
            if rec.latitude is not None and rec.longitude is not None:
                latlon = f"{rec.latitude:.4f},{rec.longitude:.4f}"
            table.add_row(
                server,
                ip,
                rec.region or "",
                rec.city or "",
                latlon,
                f"{dns_ms:.2f}",
                f"{lookup_ms:.3f}",
                "ok",
            )
    finally:
        db.close()

    console.print(table)
    console.print(
        Panel(
            "\n".join([str(db_path), dbip_attribution_text()]),
            border_style="yellow",
        )
    )


@cli.command()
@click.option("--server", "-s", required=True, help="KiwiSDR服务器地址")
@click.option("--freq", "-f", type=float, default=7.023, help="频率 (MHz)")
@click.option("--bandwidth", "-b", type=int, default=500, help="带宽 (Hz)")
@click.option(
    "--mode",
    "-m",
    type=click.Choice(["am", "cw", "usb", "lsb"]),
    default="cw",
    help="接收模式",
)
@click.option("--password", "-p", default="", help="服务器密码（如有）")
@click.option("--user", "-u", default=None, help="显示在服务器上的用户标识")
@click.option("--seconds", "-t", type=float, default=8.0, help="探测时长（秒）")
def probe(
    server: str,
    freq: float,
    bandwidth: int,
    mode: str,
    password: str,
    user: str | None,
    seconds: float,
) -> None:
    """快速探测：连接并打印音频接收/信号强度（不进入TUI）"""
    print_banner()
    asyncio.run(
        probe_mode(
            server=server,
            freq=freq,
            bandwidth=bandwidth,
            mode=mode,
            password=password,
            ident_user=user,
            seconds=seconds,
        )
    )


@cli.command()
@click.option(
    "--server",
    "-s",
    multiple=True,
    default=(),
    help="KiwiSDR服务器地址（可重复多次，按顺序作为候选）",
)
@click.option("--freq", "-f", type=float, default=7.023, help="频率 (MHz)")
@click.option("--bandwidth", "-b", type=int, default=500, help="带宽 (Hz)")
@click.option(
    "--mode",
    "-m",
    type=click.Choice(["am", "cw", "usb", "lsb"]),
    default="cw",
    help="接收模式",
)
@click.option("--password", "-p", default="", help="服务器密码（如有）")
@click.option("--user", "-u", default=None, help="显示在服务器上的用户标识")
@click.option("--seconds", "-t", type=float, default=180.0, help="侦听时长（秒）")
@click.option("--play-audio", is_flag=True, help="播放接收到的音频到默认输出设备")
@click.option("--audio-gain", type=float, default=0.5, help="播放音量增益 (0-2)")
@click.option(
    "--with-default-servers/--no-default-servers",
    default=True,
    help="是否附加内置候选服务器列表",
)
@click.option(
    "--with-registry/--no-with-registry",
    default=True,
    help="是否附加本地注册表中的候选源",
)
@click.option(
    "--registry-target",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="从注册表挑选的目标数量",
)
@click.option(
    "--precheck-concurrency",
    type=click.IntRange(1, 10),
    default=5,
    show_default=True,
    help="预检并发量（推荐 5，上限 10）",
)
@click.option(
    "--precheck-timeout",
    type=float,
    default=1.2,
    show_default=True,
    help="预检单个目标超时（秒）",
)
@click.option(
    "--precheck-verify-http/--no-precheck-verify-http",
    default=True,
    help="预检时是否请求 /VER",
)
@click.option(
    "--precheck-fetch-status/--no-precheck-fetch-status",
    default=True,
    help="预检时是否请求 /status 并跳过满员电台",
)
@click.option(
    "--scan-range",
    type=str,
    default=None,
    help="侦听过程中模拟频点扫描（MHz范围），例如：7.000-7.030",
)
@click.option(
    "--scan-step-hz",
    type=click.IntRange(50, 5000),
    default=200,
    show_default=True,
    help="扫描步进（Hz）",
)
@click.option(
    "--scan-dwell",
    type=float,
    default=3.0,
    show_default=True,
    help="每个频点停留时间（秒）",
)
@click.option(
    "--learn/--no-learn",
    default=True,
    help="是否把预检结果写入本地注册表（用于增量积累与淘汰）",
)
@click.option(
    "--max-store",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限",
)
def listen(
    server: tuple[str, ...],
    freq: float,
    bandwidth: int,
    mode: str,
    password: str,
    user: str | None,
    seconds: float,
    play_audio: bool,
    audio_gain: float,
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    precheck_concurrency: int,
    precheck_timeout: float,
    precheck_verify_http: bool,
    precheck_fetch_status: bool,
    scan_range: str | None,
    scan_step_hz: int,
    scan_dwell: float,
    learn: bool,
    max_store: int,
) -> None:
    """自动选台并侦听一段时间（可选播放音频）"""
    print_banner()
    asyncio.run(
        listen_mode(
            server,
            freq,
            bandwidth,
            mode,
            password,
            user,
            seconds=seconds,
            play_audio=play_audio,
            audio_gain=audio_gain,
            scan_range=scan_range,
            scan_step_hz=scan_step_hz,
            scan_dwell_seconds=scan_dwell,
            with_default_servers=with_default_servers,
            with_registry=with_registry,
            registry_target=registry_target,
            precheck_concurrency=precheck_concurrency,
            precheck_timeout=precheck_timeout,
            precheck_verify_http=precheck_verify_http,
            precheck_fetch_status=precheck_fetch_status,
            learn=learn,
            max_store=max_store,
        )
    )


@cli.command("hotlisten")
@click.option(
    "--server",
    "-s",
    multiple=True,
    default=(),
    help="KiwiSDR服务器地址（可重复多次，按顺序作为候选）",
)
@click.option("--password", "-p", default="", help="服务器密码（如有）")
@click.option("--user", "-u", default=None, help="显示在服务器上的用户标识")
@click.option(
    "--bandwidth", "-b", type=int, default=500, show_default=True, help="带宽 (Hz)"
)
@click.option(
    "--play-audio/--no-play-audio",
    default=True,
    show_default=True,
    help="是否播放接收到的音频到默认输出设备",
)
@click.option(
    "--audio-gain",
    type=float,
    default=0.4,
    show_default=True,
    help="播放音量增益 (0-2)",
)
@click.option(
    "--with-default-servers/--no-default-servers",
    default=True,
    help="是否附加内置候选服务器列表",
)
@click.option(
    "--with-registry/--no-with-registry",
    default=True,
    help="是否附加本地注册表中的候选源",
)
@click.option(
    "--registry-target",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="从注册表挑选的目标数量",
)
@click.option(
    "--precheck-concurrency",
    type=click.IntRange(1, 10),
    default=5,
    show_default=True,
    help="预检并发量（推荐 5，上限 10）",
)
@click.option(
    "--precheck-timeout",
    type=float,
    default=1.2,
    show_default=True,
    help="预检单个目标超时（秒）",
)
@click.option(
    "--precheck-verify-http/--no-precheck-verify-http",
    default=True,
    help="预检时是否请求 /VER",
)
@click.option(
    "--precheck-fetch-status/--no-precheck-fetch-status",
    default=True,
    help="预检时是否请求 /status 并跳过满员电台",
)
@click.option(
    "--learn/--no-learn",
    default=True,
    help="是否把预检结果写入本地注册表（用于增量积累与淘汰）",
)
@click.option(
    "--max-store",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限",
)
@click.option("--dx-call", type=str, default=None, help="仅跟踪指定 DX 呼号（可选）")
@click.option(
    "--dx-call-strict/--no-dx-call-strict",
    default=False,
    show_default=True,
    help="是否严格只看指定呼号（否则将自动放宽为全量热点）",
)
@click.option(
    "--dx-call-relax-after",
    type=click.IntRange(1, 20),
    default=3,
    show_default=True,
    help="指定 dx-call 时，连续多少次空结果后自动放宽",
)
@click.option(
    "--band",
    type=click.Choice(["40m", "20m", "17m", "15m", "12m", "10m"]),
    default=None,
    help="频段预设（可选）",
)
@click.option(
    "--modes",
    type=str,
    default="CW",
    show_default=True,
    help="DXSummit include_modes 参数（例如 CW 或 CW,RTTY）",
)
@click.option(
    "--spots-limit",
    type=click.IntRange(1, 100),
    default=30,
    show_default=True,
    help="每次拉取的 spots 数量上限",
)
@click.option(
    "--poll-seconds",
    type=float,
    default=20.0,
    show_default=True,
    help="拉取 spots 的周期（秒）",
)
@click.option(
    "--print-spots/--no-print-spots",
    default=True,
    show_default=True,
    help="是否打印每次刷新获得的 spots 概览",
)
@click.option(
    "--print-spots-interval",
    type=float,
    default=60.0,
    show_default=True,
    help="打印 spots 概览的最小间隔（秒）",
)
@click.option(
    "--max-freqs",
    type=click.IntRange(1, 30),
    default=10,
    show_default=True,
    help="每轮最多尝试的频点数",
)
@click.option(
    "--dwell-seconds",
    type=float,
    default=12.0,
    show_default=True,
    help="每个频点停留时长（秒）",
)
@click.option(
    "--total-seconds",
    type=float,
    default=180.0,
    show_default=True,
    help="总运行时长（秒）",
)
# 复盘抓样本默认策略：稳定优先（宁可漏、不可假）。提高置信度阈值，命中即落盘 WAV+JSONL；
# 默认最多抓 3 条样本就结束，便于交付给 CW 解码组做离线复盘（流解码 vs 静态解码对比）。
#
# DX Summit 交付复盘（gg 静态 / cost gate=0.35，2026-06-01）：
# - ..._21.019200MHz_dx_OM5R.wav：Pitch≈531Hz，WPM≈34.8，Cost=0.01，
#   Text=TEST CQ NS0R TEST
# - ..._14.012800MHz_dx_W2RQ.wav：Pitch≈594Hz，WPM≈32.8，Cost=0.17，
#   Text=G E ETU R5A?（仍有误码）
# - ..._28.004000MHz_dx_HB9CVQ.wav：Cost=0.41（>0.35），判定不稳定，输出为空
#
# 旧 MorseDecoder（包络+阈值）在短 chunk + 干扰下易把噪声切成最短字符（E/I/T）；
# 当前主流程流解码已切换为 gg 流式（GgMorseStreamDecoder，cost<=0.35 才出字），
# 请用同一 server/freq 做流式对比验证（OM5R 预期可稳定出现 TEST CQ NS0R TEST）。
#
# 注意：在线流式仍可能出现“人耳清晰但输出不理想/偶发误码”的情况（例如 W2RQ），
# 这通常与频偏、带宽、AGC/压缩、干扰与 chunk 边界相关；需要后续进一步研究与调参，
# 暂不在本分支继续扩展，先以“可复盘/可对比/可观测”的闭环收口。
@click.option(
    "--min-confidence",
    type=float,
    default=0.9,
    show_default=True,
    help="认为是有效解码的最小置信度阈值",
)
@click.option(
    "--save-hits/--no-save-hits",
    default=True,
    show_default=True,
    help="当检测到有效解码(hits)时保存 wav 与 jsonl 记录（用于离线回放与调参）",
)
@click.option(
    "--save-dir",
    type=str,
    default="recordings_hotlisten",
    show_default=True,
    help="命中保存目录",
)
@click.option(
    "--save-min-hits",
    type=click.IntRange(1, 999),
    default=3,
    show_default=True,
    help="触发保存的最小 hits（减少噪声误触发）",
)
@click.option(
    "--save-cooldown-seconds",
    type=float,
    default=90.0,
    show_default=True,
    help="同一频点两次保存之间的冷却时间（秒）",
)
@click.option(
    "--save-max-files",
    type=click.IntRange(1, 999),
    default=3,
    show_default=True,
    help="本次运行最多保存多少条 wav（防止刷盘）",
)
@click.option(
    "--auto-switch/--no-auto-switch",
    default=True,
    show_default=True,
    help="当前共享电台异常/无音频时是否自动切换到其他候选源",
)
def hotlisten(
    server: tuple[str, ...],
    password: str,
    user: str | None,
    bandwidth: int,
    play_audio: bool,
    audio_gain: float,
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    precheck_concurrency: int,
    precheck_timeout: float,
    precheck_verify_http: bool,
    precheck_fetch_status: bool,
    learn: bool,
    max_store: int,
    dx_call: str | None,
    dx_call_strict: bool,
    dx_call_relax_after: int,
    band: str | None,
    modes: str,
    spots_limit: int,
    poll_seconds: float,
    print_spots: bool,
    print_spots_interval: float,
    max_freqs: int,
    dwell_seconds: float,
    total_seconds: float,
    min_confidence: float,
    save_hits: bool,
    save_dir: str,
    save_min_hits: int,
    save_cooldown_seconds: float,
    save_max_files: int,
    auto_switch: bool,
) -> None:
    """DXSummit 热点导航式监听：按 spots 频点轮询并实时 CW 解码（稳定优先）"""
    print_banner()
    asyncio.run(
        dx_hotlisten_mode(
            servers=server,
            password=password,
            ident_user=user,
            bandwidth=int(bandwidth),
            play_audio=bool(play_audio),
            audio_gain=float(audio_gain),
            with_default_servers=bool(with_default_servers),
            with_registry=bool(with_registry),
            registry_target=int(registry_target),
            precheck_concurrency=int(precheck_concurrency),
            precheck_timeout=float(precheck_timeout),
            precheck_verify_http=bool(precheck_verify_http),
            precheck_fetch_status=bool(precheck_fetch_status),
            learn=bool(learn),
            max_store=int(max_store),
            dx_call=dx_call,
            dx_call_strict=bool(dx_call_strict),
            dx_call_relax_after=int(dx_call_relax_after),
            band=band,
            modes=str(modes),
            spots_limit=int(spots_limit),
            poll_seconds=float(poll_seconds),
            print_spots=bool(print_spots),
            print_spots_interval=float(print_spots_interval),
            max_freqs=int(max_freqs),
            dwell_seconds=float(dwell_seconds),
            total_seconds=float(total_seconds),
            min_confidence=float(min_confidence),
            save_hits=bool(save_hits),
            save_dir=str(save_dir),
            save_min_hits=int(save_min_hits),
            save_cooldown_seconds=float(save_cooldown_seconds),
            save_max_files=int(save_max_files),
            auto_switch=bool(auto_switch),
        )
    )


@cli.command("replay-hits")
@click.option(
    "--jsonl",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default="recordings_hotlisten/hotlisten_hits.jsonl",
    show_default=True,
    help="hotlisten 命中记录（JSONL，字段含 wav 路径）",
)
@click.option(
    "--wav",
    "wavs",
    multiple=True,
    default=(),
    help="直接指定 wav 路径（可重复；指定后将忽略 --jsonl）",
)
@click.option(
    "--limit",
    type=click.IntRange(1, 999),
    default=3,
    show_default=True,
    help="最多复跑多少条 wav（用于快速对比验证）",
)
@click.option(
    "--chunk-ms",
    type=float,
    default=40.0,
    show_default=True,
    help="模拟流式输入的 chunk 大小（毫秒）",
)
@click.option(
    "--realtime/--no-realtime",
    default=False,
    show_default=True,
    help="是否按真实时间 sleep，模拟实时流式（默认快速跑完）",
)
@click.option(
    "--play-audio/--no-play-audio",
    default=False,
    show_default=True,
    help="是否播放 wav 音频（更贴近在线听感；建议同时开启 --realtime）",
)
@click.option(
    "--audio-gain",
    type=float,
    default=0.4,
    show_default=True,
    help="播放音量增益 (0-2)",
)
@click.option(
    "--max-cost",
    type=float,
    default=0.35,
    show_default=True,
    help="gg 输出 gate：cost <= max_cost 才出字（稳定优先）",
)
@click.option(
    "--trace/--no-trace",
    default=False,
    show_default=True,
    help="是否打印每次 chunk 的解码输出（用于对比流式行为；可能较刷屏）",
)
def replay_hits(
    jsonl: str,
    wavs: tuple[str, ...],
    limit: int,
    chunk_ms: float,
    realtime: bool,
    play_audio: bool,
    audio_gain: float,
    max_cost: float,
    trace: bool,
) -> None:
    """用“流式喂入”的方式复跑保存下来的 WAV（尽可能模拟在线 chunk 行为）。"""
    import json
    import math

    from echofist.core.audio_io import read_wav_pcm16_mono
    from echofist.core.morse_decoder import GgMorseStreamDecoder

    print_banner()

    wav_paths: list[str] = []
    if wavs:
        wav_paths = [str(x) for x in wavs if str(x).strip()]
    else:
        raw = Path(str(jsonl)).read_text(encoding="utf-8")
        for line in raw.splitlines():
            text = str(line).strip()
            if not text:
                continue
            obj = json.loads(text)
            wav_path = str(obj.get("wav", "")).strip()
            if wav_path:
                wav_paths.append(wav_path)

    if not wav_paths:
        raise click.ClickException("没有找到任何 wav 条目（请检查 --jsonl 或 --wav）")

    lim = int(limit)
    wav_paths = wav_paths[:lim]

    for wav_path in wav_paths:
        sr, samples = read_wav_pcm16_mono(wav_path)
        sr_i = int(sr)
        if sr_i <= 0:
            raise click.ClickException(f"无效采样率: {sr}")
        if samples.size == 0:
            console.print(f"[dim]skip empty wav: {wav_path}[/dim]")
            continue

        chunk_n = int(round(float(chunk_ms) / 1000.0 * float(sr_i)))
        chunk_n = max(1, int(chunk_n))

        player: AudioPlayer | None = None
        if play_audio:
            realtime = True
            player = AudioPlayer(
                input_rate=sr_i,
                gain=float(audio_gain),
            )
            player.start()

        decoder = GgMorseStreamDecoder(
            sample_rate_in=sr_i,
            history_s=3.0,
            wpm_min=12,
            wpm_max=40,
            coarse_wpm_step=5,
            min_on_dits=0.4,
            min_off_dits=0.25,
            emit_cost_gate=float(max_cost),
            full_search_period_frames=4,
            tracking_level_delta=10,
        )

        pieces: list[str] = []
        last_print_at = -1.0
        last_cost = math.nan
        last_pitch = math.nan
        last_wpm = math.nan
        for i in range(0, int(samples.size), int(chunk_n)):
            chunk = samples[i : i + int(chunk_n)]
            if chunk.size == 0:
                break
            if player is not None:
                player.feed(chunk)

            res = decoder.feed(chunk)
            if str(res.text).strip():
                pieces.append(str(res.text))

            if trace:
                now_s = float(i) / float(sr_i)
                cost = float(res.cost)
                pitch = float(res.pitch_hz)
                wpm = float(res.speed_wpm)
                changed = (
                    (not math.isfinite(last_cost))
                    or abs(cost - float(last_cost)) >= 0.05
                    or abs(pitch - float(last_pitch)) >= 20.0
                    or abs(wpm - float(last_wpm)) >= 2.0
                )
                should_print = (
                    bool(str(res.text).strip())
                    or changed
                    or (
                        (not math.isfinite(last_print_at))
                        or (now_s - last_print_at) >= 1.0
                    )
                )
                if should_print:
                    last_print_at = now_s
                    console.print(
                        f"[dim]t={now_s:6.2f}s pitch={pitch:6.1f}Hz "
                        f"wpm={wpm:5.1f} cost={cost:4.2f} "
                        f"text={str(res.text).strip() or '-'}[/dim]"
                    )
                last_cost = cost
                last_pitch = pitch
                last_wpm = wpm

            if realtime:
                time.sleep(float(chunk.size) / float(sr_i))

        if player is not None:
            player.stop()

        tail = decoder.flush(tail_s=0.6)
        if str(tail.text).strip():
            pieces.append(str(tail.text))

        text = "".join(pieces)
        collapsed = " ".join(str(text).strip().split())

        last = decoder.get_last_good() or tail
        cost = float(last.cost)
        ok = bool(collapsed) and cost <= float(max_cost)
        final_text = collapsed if ok else ""
        console.print(
            Panel(
                "\n".join(
                    [
                        f"wav: {wav_path}",
                        f"sample_rate: {sr_i}",
                        f"chunk_ms: {float(chunk_ms):.1f}  chunk_n: {int(chunk_n)}",
                        f"max_cost: {float(max_cost):.2f}",
                        f"last pitch≈{float(last.pitch_hz):.1f}Hz  "
                        f"wpm≈{float(last.speed_wpm):.1f}  "
                        f"cost={float(cost):.2f}",
                        f"text: {final_text or '-'}",
                    ]
                ),
                title="Replay Hits (stream-like)",
                border_style="cyan",
            )
        )


@cli.command()
@click.option("--list", "-l", is_flag=True, help="列出可用的KiwiSDR服务器")
def servers(list: bool) -> None:
    """管理KiwiSDR服务器"""
    if list:
        # 这里应该从网络获取服务器列表
        # 暂时使用示例数据
        example_servers = [
            {
                "name": "PA3GJX",
                "location": "IJsselmuiden, Netherlands",
                "freq_range": "0-30MHz",
                "users": 2,
                "max_users": 4,
                "snr": 20,
            },
            {
                "name": "G0MJW",
                "location": "UK",
                "freq_range": "0-30MHz",
                "users": 1,
                "max_users": 4,
                "snr": 15,
            },
        ]
        print_kiwi_servers(example_servers)


@cli.group()
def sources() -> None:
    """管理 KiwiSDR 源注册表（增量积累与淘汰）"""
    pass


@sources.command("fetch")
@click.option(
    "--limit",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="本次最多引入的新源数量（温和增量）",
)
@click.option(
    "--timeout",
    type=float,
    default=8.0,
    show_default=True,
    help="拉取公共目录的超时（秒）",
)
@click.option(
    "--html-file",
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    default=None,
    help="从本地HTML文件提取（用于被反爬/验证码拦截时的离线导入）",
)
@click.option(
    "--html-stdin",
    is_flag=True,
    help="从标准输入读取HTML并提取（用于被反爬/验证码拦截时的离线导入）",
)
@click.option(
    "--max-total",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限（超过将删除最差记录）",
)
def sources_fetch(
    limit: int,
    timeout: float,
    html_file: str | None,
    html_stdin: bool,
    max_total: int,
) -> None:
    """从公共目录增量引入 KiwiSDR 源（去重 + 端口范围过滤）"""
    print_banner()
    registry = KiwiSourceRegistry()
    try:
        if html_stdin:
            html = sys.stdin.read()
            candidates = parse_kiwi_public_text(html)
        elif html_file:
            html = Path(html_file).read_text(encoding="utf-8", errors="ignore")
            candidates = parse_kiwi_public_text(html)
        else:
            candidates = asyncio.run(fetch_public_kiwi_sources(timeout_seconds=timeout))
        added = registry.add_sources(candidates, daily_cap=limit, max_total=max_total)
        stats = registry.stats()
    finally:
        registry.close()
    console.print(
        Panel(
            f"新增：{added}\n启用：{stats['enabled']}\n总量：{stats['total']}",
            title="拉取完成",
            border_style="green",
        )
    )
    if not candidates:
        console.print(
            Panel(
                "未提取到任何服务器条目。\n"
                "可能原因：公共目录返回验证码/反爬页面，或网络环境无法直连。\n\n"
                "可选方案：\n"
                "1) 使用 sources add 按提示粘贴 host:port 列表（推荐）\n"
                "2) 浏览器打开 http://kiwisdr.com/public/ 或 https://rx.kiwisdr.com/ ，"
                "保存页面HTML后用 --html-file 导入\n"
                "3) 将HTML内容粘贴到命令行并用 --html-stdin 导入（Ctrl-D 结束）",
                title="提示",
                border_style="yellow",
            )
        )


@sources.command("add")
def sources_add() -> None:
    """交互式添加源：粘贴 host:port 列表并写入注册表"""
    localizer = print_banner()
    t = localizer.t
    registry = KiwiSourceRegistry()
    config = load_config()
    max_total = int(config.kiwi_sources.max_total)

    try:
        public_urls = [
            "https://rx.kiwisdr.com/",
            "https://rx.kiwisdr.com/public/",
            "https://kiwisdr.com/public/",
        ]

        def render_step1() -> Panel:
            body = Text.from_markup(
                "第 1 步：去网页复制“原始内容”\n\n"
                "请先打开下面任意一个网址（任选其一即可）：\n"
                f"- [link={public_urls[0]}]{public_urls[0]}[/link]\n"
                f"- [link={public_urls[1]}]{public_urls[1]}[/link]\n"
                f"- [link={public_urls[2]}]{public_urls[2]}[/link]\n\n"
                "在页面里随便滚动一下，然后把页面上能看到的服务器列表相关内容尽量多地复制出来。\n"
                "（可以是一大段文字/链接/杂乱内容都没关系，这一步不需要整理）"
            )
            return Panel(body, title="添加源（第 1/3 步）", border_style="cyan")

        while True:
            console.print(render_step1())
            action = _select_menu(
                title="第 1 步",
                options=["已复制原始内容", "打开网页（自动）", "取消（VY 73）"],
                render_option=lambda s: str(s),
                default_index=0,
                help_text=t("common.menu_help"),
            )
            if action == "取消（VY 73）" or action is None:
                console.print("[dim]VY 73[/dim]")
                return
            if action == "打开网页（自动）":
                try:
                    import webbrowser

                    webbrowser.open(public_urls[0])
                except Exception:
                    pass
                continue
            if action == "已复制原始内容":
                break

        templates = _ai_prompt_templates()
        template_index = 0
        while template_index < len(templates):
            console.print(
                Panel(
                    templates[template_index],
                    title=f"提示词模板 {template_index + 1}/3（第 2/3 步）",
                    border_style="yellow",
                )
            )
            action = _select_menu(
                title="第 2 步",
                options=[
                    "我已在 AI 得到 host:port 列表",
                    "换下一模板",
                    "取消（VY 73）",
                ],
                render_option=lambda s: str(s),
                default_index=0,
                help_text=t("common.menu_help"),
            )
            if action == "取消（VY 73）" or action is None:
                console.print("[dim]VY 73[/dim]")
                return
            if action == "换下一模板":
                template_index += 1
                continue
            if action == "我已在 AI 得到 host:port 列表":
                while True:
                    console.print(
                        Panel(
                            _server_list_format_help(),
                            title="添加源（第 3/3 步）",
                            border_style="cyan",
                        )
                    )
                    servers, invalid, lines_read, truncated = _read_servers_block()
                    if not servers:
                        hint = (
                            "没有收到任何输入。\n"
                            "请把 AI 输出的 host:port 列表粘贴进来，然后连按两次回车结束。"
                            if lines_read <= 0
                            else (
                                f"已读取 {lines_read} 行，但未匹配到服务器条目。\n"
                                "请确认 AI 输出是“每行一个 host:port”，或返回上一页更换提示词模板。"
                            )
                        )
                        console.print(
                            Panel(
                                hint,
                                title="未解析到服务器条目",
                                border_style="yellow",
                            )
                        )
                        action2 = _select_menu(
                            title="未解析到服务器条目",
                            options=["重新粘贴", "返回模板", "取消（VY 73）"],
                            render_option=lambda s: str(s),
                            default_index=0,
                            help_text=t("common.menu_help"),
                        )
                        if action2 == "取消（VY 73）" or action2 is None:
                            console.print("[dim]VY 73[/dim]")
                            return
                        if action2 == "返回模板":
                            template_index += 1
                            break
                        continue

                    preview = "\n".join(servers[:12])
                    console.print(
                        Panel(
                            f"解析到：{len(servers)} 条（疑似无效片段：{invalid}）"
                            f"{'（已截断）' if truncated else ''}\n\n{preview}",
                            title="预览",
                            border_style="green",
                        )
                    )
                    action3 = _select_menu(
                        title="下一步",
                        options=["导入", "重试粘贴", "取消（VY 73）"],
                        render_option=lambda s: str(s),
                        default_index=0,
                        help_text=t("common.menu_help"),
                    )
                    if action3 == "重试粘贴":
                        continue
                    if action3 == "取消（VY 73）" or action3 is None:
                        console.print("[dim]VY 73[/dim]")
                        return

                    added = registry.add_sources(
                        servers,
                        daily_cap=len(servers),
                        max_total=max_total,
                    )
                    stats = registry.stats()
                    console.print(
                        Panel(
                            f"新增：{added}\n启用：{stats['enabled']}\n总量：{stats['total']}",
                            title="导入完成",
                            border_style="green",
                        )
                    )
                    return

                continue

        console.print("[dim]三套模板仍未得到可用列表，VY 73[/dim]")
    finally:
        registry.close()


@sources.command("list")
@click.option(
    "--limit",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="显示数量",
)
@click.option(
    "--all/--enabled-only",
    default=False,
    help="是否包含已淘汰/禁用源",
)
def sources_list(limit: int, all: bool) -> None:
    """列出注册表中的源（按评分排序）"""
    print_banner()
    registry = KiwiSourceRegistry()
    try:
        items = registry.list_sources(limit=limit, enabled_only=not all)
        stats = registry.stats()
    finally:
        registry.close()
    console.print(
        Panel(
            f"启用：{stats['enabled']} / 总量：{stats['total']}",
            title="注册表统计",
            border_style="cyan",
        )
    )
    print_kiwi_registry_summaries(items)


@sources.command("prune")
@click.option(
    "--max-total",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限",
)
def sources_prune(max_total: int) -> None:
    """淘汰不稳定源并维持上限"""
    print_banner()
    registry = KiwiSourceRegistry()
    try:
        disabled = registry.prune(max_total=max_total)
        stats = registry.stats()
    finally:
        registry.close()
    console.print(
        Panel(
            f"本次禁用：{disabled}\n启用：{stats['enabled']}\n总量：{stats['total']}",
            title="淘汰完成",
            border_style="yellow",
        )
    )


@sources.command("history")
@click.option("--server", "-s", required=True, help="KiwiSDR服务器地址")
@click.option(
    "--limit",
    type=click.IntRange(1, 200),
    default=30,
    show_default=True,
    help="显示条数",
)
def sources_history(server: str, limit: int) -> None:
    """查看单个源的扫描历史"""
    print_banner()
    registry = KiwiSourceRegistry()
    try:
        rows = registry.list_history(server, limit=limit)
    finally:
        registry.close()
    console.print(Panel(server, title="目标服务器", border_style="cyan"))
    print_kiwi_history(rows)


@cli.command()
@click.option(
    "--server",
    "-s",
    multiple=True,
    default=(),
    help="KiwiSDR服务器地址（可重复多次，按顺序作为候选）",
)
@click.option(
    "--with-default-servers/--no-default-servers",
    default=True,
    help="是否附加内置候选服务器列表",
)
@click.option(
    "--with-registry/--no-with-registry",
    default=True,
    help="是否附加本地注册表中的源（用于逐日积累的候选池）",
)
@click.option(
    "--registry-target",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="从注册表挑选的目标数量（建议 ≥ 50）",
)
@click.option(
    "--concurrency",
    type=click.IntRange(1, 10),
    default=5,
    show_default=True,
    help="并发量（推荐 5，上限 10）",
)
@click.option(
    "--timeout",
    type=float,
    default=1.2,
    show_default=True,
    help="单个目标超时（秒）",
)
@click.option(
    "--verify-http/--no-verify-http",
    default=True,
    help="是否请求 /VER 以获取 KiwiSDR 时间戳信息",
)
@click.option(
    "--learn/--no-learn",
    default=True,
    help="是否把扫描结果写入本地注册表（用于淘汰与累计）",
)
@click.option(
    "--max-store",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限",
)
def scan(
    server: tuple[str, ...],
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    concurrency: int,
    timeout: float,
    verify_http: bool,
    learn: bool,
    max_store: int,
) -> None:
    """扫描 KiwiSDR 源的网络可达性（低开销：TCP 直连 + 可选 /VER）"""
    print_banner()
    targets: list[str] = []
    results: list[KiwiReachabilityResult] = []
    registry: KiwiSourceRegistry | None = None
    try:
        if with_registry or learn:
            try:
                registry = KiwiSourceRegistry()
            except Exception:
                registry = None
        if with_registry and registry is not None:
            for s in registry.pick_servers(target=registry_target):
                if s and s not in targets:
                    targets.append(s)
        defaults = _default_server_candidates() if with_default_servers else []
        for s in list(server) + defaults:
            if s and s not in targets:
                targets.append(s)

        results = asyncio.run(
            scan_kiwi_reachability(
                targets,
                concurrency=concurrency,
                timeout_seconds=timeout,
                verify_http=verify_http,
            )
        )
        if learn and registry is not None:
            try:
                added, disabled = registry.record_scans(results, max_total=max_store)
                console.print(
                    Panel(
                        f"新增：{added}\n本次禁用：{disabled}",
                        title="学习完成",
                        border_style="green",
                    )
                )
            except Exception as e:
                console.print(
                    f"[dim]注册表写入失败，已跳过学习：{type(e).__name__}[/dim]"
                )
    finally:
        if registry is not None:
            registry.close()
    print_kiwi_scan_results(results)


@cli.command()
@click.option(
    "--server",
    "-s",
    multiple=True,
    default=(),
    help="KiwiSDR服务器地址（可重复多次，按顺序作为候选）",
)
@click.option(
    "--band",
    type=click.Choice(["40m", "20m", "17m", "15m", "12m", "10m"]),
    default=None,
    help="频段预设",
)
@click.option("--freq", "-f", type=float, default=None, help="频率 (MHz)")
@click.option("--bandwidth", "-b", type=int, default=500, help="带宽 (Hz)")
@click.option("--password", "-p", default="", help="服务器密码（如有）")
@click.option("--user", "-u", default=None, help="显示在服务器上的用户标识")
@click.option("--play-audio", is_flag=True, help="播放接收到的音频到默认输出设备")
@click.option("--audio-gain", type=float, default=0.4, help="播放音量增益 (0-2)")
@click.option("--wizard/--no-wizard", default=True, help="启动前使用交互式参数向导")
@click.option(
    "--with-default-servers/--no-default-servers",
    default=True,
    help="是否附加内置候选服务器列表作为自动切换的后备",
)
@click.option(
    "--with-registry/--no-with-registry",
    default=True,
    help="是否附加本地注册表的候选源作为自动切换的后备",
)
@click.option(
    "--registry-target",
    type=click.IntRange(1, 200),
    default=50,
    show_default=True,
    help="从注册表挑选的目标数量",
)
@click.option(
    "--auto-switch/--no-auto-switch",
    default=True,
    help="断流时是否自动切换到下一个候选服务器",
)
@click.option(
    "--precheck/--no-precheck",
    default=True,
    help="启动时并发预检候选服务器可达性（降低逐个长超时）",
)
@click.option(
    "--precheck-concurrency",
    type=click.IntRange(1, 10),
    default=5,
    show_default=True,
    help="预检并发量（推荐 5，上限 10）",
)
@click.option(
    "--precheck-timeout",
    type=float,
    default=1.2,
    show_default=True,
    help="预检单个目标超时（秒）",
)
@click.option(
    "--precheck-verify-http/--no-precheck-verify-http",
    default=True,
    help="预检时是否请求 /VER",
)
@click.option(
    "--learn/--no-learn",
    default=True,
    help="启动预检结果是否写入本地注册表（用于增量积累与淘汰）",
)
@click.option(
    "--max-store",
    type=click.IntRange(50, 1000),
    default=1000,
    show_default=True,
    help="注册表总量上限",
)
@click.option(
    "--mode",
    "-m",
    type=click.Choice(["am", "cw", "usb", "lsb"]),
    default="cw",
    help="接收模式",
)
def monitor(
    server: tuple[str, ...],
    band: str | None,
    freq: float | None,
    bandwidth: int,
    password: str,
    user: str | None,
    play_audio: bool,
    audio_gain: float,
    with_default_servers: bool,
    with_registry: bool,
    registry_target: int,
    auto_switch: bool,
    precheck: bool,
    precheck_concurrency: int,
    precheck_timeout: float,
    precheck_verify_http: bool,
    learn: bool,
    max_store: int,
    wizard: bool,
    mode: str,
) -> None:
    """监听模式 - 实时解码CW信号"""
    from echofist.config import update_config

    app_config = load_config()
    localizer, supported_languages = get_ui_localizer(app_config.ui.language)
    localizer = print_banner(localizer)
    resolved_servers = server
    resolved_band = band
    resolved_freq: float | None = freq
    use_wizard = wizard and sys.stdin.isatty() and sys.stdout.isatty()

    if use_wizard:
        while True:
            (
                resolved_servers,
                resolved_band,
                resolved_freq,
                localizer,
            ) = _prompt_monitor_wizard(
                servers=resolved_servers,
                band=resolved_band,
                freq=resolved_freq,
                with_default_servers=with_default_servers,
                localizer=localizer,
                supported_languages=supported_languages,
            )
            if localizer.language != app_config.ui.language:
                app_config = update_config({"ui": {"language": localizer.language}})
            action = asyncio.run(
                monitor_mode(
                    resolved_servers,
                    float(resolved_freq),
                    bandwidth,
                    mode,
                    password,
                    user,
                    play_audio,
                    audio_gain,
                    precheck=precheck,
                    precheck_concurrency=precheck_concurrency,
                    precheck_timeout=precheck_timeout,
                    precheck_verify_http=precheck_verify_http,
                    with_registry=with_registry,
                    registry_target=registry_target,
                    learn=learn,
                    max_store=max_store,
                    with_default_servers=with_default_servers,
                    auto_switch=auto_switch,
                    interactive=True,
                    localizer=localizer,
                    supported_languages=supported_languages,
                )
            )
            if action == "restart":
                resolved_servers = ()
                resolved_band = None
                resolved_freq = None
                continue
            break
    else:
        if not resolved_servers:
            raise click.ClickException(localizer.t("monitor.cli_missing_server"))
        if resolved_freq is None:
            presets = _band_presets()
            if resolved_band and resolved_band in presets:
                resolved_freq = presets[resolved_band][0][1]
            else:
                raise click.ClickException(localizer.t("monitor.cli_missing_freq"))
        asyncio.run(
            monitor_mode(
                resolved_servers,
                float(resolved_freq),
                bandwidth,
                mode,
                password,
                user,
                play_audio,
                audio_gain,
                precheck=precheck,
                precheck_concurrency=precheck_concurrency,
                precheck_timeout=precheck_timeout,
                precheck_verify_http=precheck_verify_http,
                with_registry=with_registry,
                registry_target=registry_target,
                learn=learn,
                max_store=max_store,
                with_default_servers=with_default_servers,
                auto_switch=auto_switch,
                localizer=localizer,
                supported_languages=supported_languages,
            )
        )


@cli.command()
@click.option("--server", "-s", required=True, help="KiwiSDR服务器地址")
@click.option("--freq", "-f", type=float, default=7.023, help="频率 (MHz)")
@click.option("--callsign", "-c", help="您的呼号")
@click.option("--password", "-p", default="", help="服务器密码（如有）")
@click.option("--play-audio", is_flag=True, help="播放接收到的音频到默认输出设备")
@click.option("--audio-gain", type=float, default=0.4, help="播放音量增益 (0-2)")
@click.option("--auto-suggest", "-a", is_flag=True, help="自动提供应答建议")
def qso(
    server: str,
    freq: float,
    callsign: str | None,
    password: str,
    play_audio: bool,
    audio_gain: float,
    auto_suggest: bool,
) -> None:
    """QSO模式 - 半自动通联"""
    print_banner()
    asyncio.run(
        qso_mode(
            server,
            freq,
            callsign,
            auto_suggest,
            password,
            play_audio,
            audio_gain,
        )
    )


@cli.command()
@click.option("--freq-range", "-r", default="7.000-7.030", help="频率范围 (MHz)")
@click.option("--contest", "-c", is_flag=True, help="比赛模式")
def auto(freq_range: str, contest: bool) -> None:
    """全自动模式 - 自动扫描和应答"""
    print_banner()
    console.print("[yellow]全自动模式正在开发中...[/yellow]")
    console.print(f"频率范围: [cyan]{freq_range}[/cyan]")
    console.print(f"比赛模式: [green]{'是' if contest else '否'}[/green]")


@cli.command("decode-wavs")
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=str),
    required=True,
    help="包含 WAV 文件的目录",
)
@click.option(
    "--glob",
    "glob_pattern",
    default="*.wav",
    show_default=True,
    help="文件匹配模式（glob）",
)
@click.option(
    "--limit",
    type=click.IntRange(0, 2000),
    default=0,
    show_default=True,
    help="最多处理的文件数（0 表示不限制）",
)
@click.option(
    "--min-seconds",
    type=float,
    default=20.0,
    show_default=True,
    help="忽略时长小于该值的短音频（秒）",
)
@click.option(
    "--backend",
    type=click.Choice(["gg"], case_sensitive=False),
    default="gg",
    show_default=True,
    help="解码后端：gg=ggmorse 风格复刻（4k+STFFT+滑动能量+cost）",
)
@click.option(
    "--gg-max-cost",
    type=float,
    default=0.35,
    show_default=True,
    help="gg：最大允许 cost（超过则认为不稳定并丢弃输出）",
)
@click.option(
    "--gg-wpm-min",
    type=int,
    default=12,
    show_default=True,
    help="gg：扫描最小 WPM",
)
@click.option(
    "--gg-wpm-max",
    type=int,
    default=40,
    show_default=True,
    help="gg：扫描最大 WPM",
)
@click.option(
    "--gg-history-s",
    type=float,
    default=3.0,
    show_default=True,
    help="gg：分析窗口长度（秒）",
)
@click.option(
    "--gg-coarse-wpm-step",
    type=int,
    default=5,
    show_default=True,
    help="gg：粗扫 WPM 步长（5 更精细但更耗 CPU；10 更快）",
)
@click.option(
    "--gg-min-on-dits",
    type=float,
    default=0.4,
    show_default=True,
    help="gg：最小 on 时长（dit 倍数），低于此值视为毛刺噪声",
)
@click.option(
    "--gg-min-off-dits",
    type=float,
    default=0.25,
    show_default=True,
    help="gg：最小 off 时长（dit 倍数），低于此值会触发缝合",
)
@click.option(
    "--gg-full-search-period-frames",
    type=int,
    default=4,
    show_default=True,
    help="gg：每隔多少帧做一次全量搜索（越大越省 CPU，但跟踪恢复慢）",
)
@click.option(
    "--gg-tracking-level-delta",
    type=int,
    default=10,
    show_default=True,
    help="gg：跟踪模式下 level 搜索半径（best_level±delta）",
)
@click.option(
    "--out",
    "out_jsonl",
    type=click.Path(dir_okay=False, path_type=str),
    default=None,
    help="可选：输出 jsonl 明细到指定路径",
)
def decode_wavs(
    directory: str,
    glob_pattern: str,
    limit: int,
    min_seconds: float,
    backend: str,
    gg_max_cost: float,
    gg_wpm_min: int,
    gg_wpm_max: int,
    gg_history_s: float,
    gg_coarse_wpm_step: int,
    gg_min_on_dits: float,
    gg_min_off_dits: float,
    gg_full_search_period_frames: int,
    gg_tracking_level_delta: int,
    out_jsonl: str | None,
) -> None:
    import json
    import wave
    from pathlib import Path

    import numpy as np
    from rich.table import Table

    from echofist.core.morse_decoder import gg_decode_mono

    if str(backend).lower() != "gg":
        raise click.ClickException(f"不支持的 backend: {backend}")

    base = Path(directory)
    paths = sorted(base.glob(glob_pattern))
    wavs = [p for p in paths if p.is_file() and p.suffix.lower() == ".wav"]
    if limit > 0:
        wavs = wavs[: int(limit)]
    if not wavs:
        raise click.ClickException("未找到任何 WAV 文件")

    def read_wav_pcm16_mono(path: Path) -> tuple[int, np.ndarray]:
        with wave.open(str(path), "rb") as wf:
            sr = int(wf.getframerate())
            ch = int(wf.getnchannels())
            sw = int(wf.getsampwidth())
            n = int(wf.getnframes())
            raw = wf.readframes(n)
        if sr <= 0:
            raise click.ClickException(f"{path}: invalid sample rate")
        if sw != 2:
            raise click.ClickException(f"{path}: only 16-bit PCM supported")
        x = np.frombuffer(raw, dtype=np.int16)
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
        y = (x.astype(np.float32) / 32768.0).astype(np.float32, copy=False)
        return sr, y

    table = Table(title="离线解码（WAV）")
    table.add_column("File", overflow="fold")
    table.add_column("Sec", justify="right", no_wrap=True)
    table.add_column("Hits", justify="right", no_wrap=True)
    table.add_column("MaxConf", justify="right", no_wrap=True)
    table.add_column("Pitch", justify="right", no_wrap=True)
    table.add_column("WPM", justify="right", no_wrap=True)
    table.add_column("Cost", justify="right", no_wrap=True)
    table.add_column("Text", overflow="fold")

    out_fp = None
    if out_jsonl is not None and str(out_jsonl).strip():
        out_path = Path(str(out_jsonl).strip())
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_fp = out_path.open("w", encoding="utf-8")

    total_hits = 0
    skipped_short = 0
    try:
        for p in wavs:
            sr, x = read_wav_pcm16_mono(p)
            seconds = float(x.size) / float(sr)
            if float(seconds) < float(min_seconds):
                skipped_short += 1
                continue

            res = gg_decode_mono(
                x,
                sample_rate=int(sr),
                history_s=float(gg_history_s),
                wpm_min=int(gg_wpm_min),
                wpm_max=int(gg_wpm_max),
                coarse_wpm_step=int(gg_coarse_wpm_step),
                min_on_dits=float(gg_min_on_dits),
                min_off_dits=float(gg_min_off_dits),
                emit_cost_gate=float(gg_max_cost),
                full_search_period_frames=int(gg_full_search_period_frames),
                tracking_level_delta=int(gg_tracking_level_delta),
            )
            conf = float(res.confidence)
            cost = float(res.cost)
            ok = bool(res.text) and cost <= float(gg_max_cost)
            text = str(res.text).strip() if ok else ""
            hits = int(sum(1 for ch in text if str(ch).isalnum())) if ok else 0
            total_hits += int(hits)

            text_snip = text[:120] + ("…" if len(text) > 120 else "")
            table.add_row(
                str(p.name),
                f"{seconds:.1f}",
                str(int(hits)),
                f"{conf:.2f}",
                f"{float(res.pitch_hz):.0f}" if float(res.pitch_hz) > 0.0 else "0",
                f"{float(res.speed_wpm):.1f}" if float(res.speed_wpm) > 0.0 else "0.0",
                f"{float(cost):.2f}" if float(cost) > 0.0 else "0.00",
                text_snip,
            )

            if out_fp is not None:
                rec = {
                    "file": str(p),
                    "sample_rate": int(sr),
                    "seconds": float(seconds),
                    "hits": int(hits),
                    "max_conf": float(conf),
                    "backend": "gg",
                    "pitch_hz": float(res.pitch_hz),
                    "speed_wpm": float(res.speed_wpm),
                    "cost": float(cost),
                    "gg_history_s": float(gg_history_s),
                    "gg_wpm_min": int(gg_wpm_min),
                    "gg_wpm_max": int(gg_wpm_max),
                    "gg_coarse_wpm_step": int(gg_coarse_wpm_step),
                    "gg_min_on_dits": float(gg_min_on_dits),
                    "gg_min_off_dits": float(gg_min_off_dits),
                    "gg_full_search_period_frames": int(gg_full_search_period_frames),
                    "gg_tracking_level_delta": int(gg_tracking_level_delta),
                    "gg_max_cost": float(gg_max_cost),
                    "text": text,
                }
                out_fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    finally:
        if out_fp is not None:
            out_fp.close()

    print_banner()
    console.print(table)
    console.print(
        Panel(
            "\n".join(
                [
                    f"文件数: {len(wavs)}",
                    f"跳过短音频(<{float(min_seconds):.1f}s): {skipped_short}",
                    f"总 hits: {total_hits}",
                ]
            ),
            title="汇总",
        )
    )


def main() -> None:
    """主函数"""
    try:
        cli()
    except KeyboardInterrupt:
        console.print("\n[yellow]程序已终止[/yellow]")
        sys.exit(0)
    except Exception as e:
        logger.error(f"程序错误: {e}")
        console.print(f"[red]错误: {e}[/red]")
        sys.exit(1)


if __name__ == "__main__":
    main()
