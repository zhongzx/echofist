from __future__ import annotations

import ast
import re
from collections import deque
from dataclasses import dataclass

from echofist.core.callsign_prefix_rules import (
    detect_dxcc_entity,
    normalize_callsign_token,
)


def clean_and_extract_qso(raw_text: str) -> list[dict[str, str]]:
    content = _extract_rx_payload(raw_text)
    tokens = _tokenize_and_filter_noise(content)
    tokens = _glue_callsign_fragments(tokens)

    results: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if _is_report_token(token) or _is_zone_token(token):
            i += 1
            continue

        if not _is_callsign_shape(token):
            i += 1
            continue

        entity = detect_dxcc_entity(token)
        if entity is None:
            i += 1
            continue

        report: str | None = None
        zone: str | None = None
        for t in tokens[i + 1 : i + 6]:
            if report is None and _is_report_token(t):
                report = t
                continue
            if zone is None and _is_zone_token(t):
                zone = t
                continue
            if report is not None and zone is not None:
                break

        if zone is not None:
            if report is None:
                report = "5NN"
            key = (token, zone)
            if key not in seen:
                results.append(
                    {
                        "callsign": token,
                        "entity": entity,
                        "report": report,
                        "zone": zone,
                    }
                )
                seen.add(key)

        i += 1

    return results


_RX_PAYLOAD_RE = re.compile(r"rx='(.*?)'", re.DOTALL)


def _extract_rx_payload(raw_text: str) -> str:
    matches = _RX_PAYLOAD_RE.findall(raw_text)
    if matches:
        return "\n".join(matches)
    return raw_text


def _is_report_token(token: str) -> bool:
    if token == "599":
        return True
    if not token.startswith("5"):
        return False
    if len(token) not in (2, 3):
        return False
    return all(ch in {"5", "N", "9"} for ch in token)


def _is_zone_token(token: str) -> bool:
    return len(token) == 2 and token.isdigit()


def _is_callsign_shape(token: str) -> bool:
    if "/" in token:
        return False
    if not (3 <= len(token) <= 10):
        return False
    has_digit = any(ch.isdigit() for ch in token)
    has_alpha = any(ch.isalpha() for ch in token)
    if not (has_digit and has_alpha):
        return False
    if not token.isalnum():
        return False
    return True


def _tokenize_and_filter_noise(text: str) -> list[str]:
    raw_tokens = (normalize_callsign_token(t) for t in text.split())
    tokens: list[str] = []
    for tok in raw_tokens:
        if not tok:
            continue
        if len(tok) == 1 and tok in {"E", "T", "I"}:
            continue
        if len(tok) == 2 and all(ch in {"E", "T", "I"} for ch in tok):
            continue
        tokens.append(tok)
    return tokens


def _glue_callsign_fragments(tokens: list[str]) -> list[str]:
    glued: list[str] = []
    i = 0
    while i < len(tokens):
        t0 = tokens[i]
        if i + 1 < len(tokens):
            t1 = tokens[i + 1]
            if (
                not _is_report_token(t0)
                and not _is_report_token(t1)
                and not _is_zone_token(t0)
                and not _is_zone_token(t1)
                and "/" not in t0
                and "/" not in t1
            ):
                candidate = t0 + t1
                if (
                    _is_callsign_shape(candidate)
                    and detect_dxcc_entity(candidate) is not None
                    and (len(t0) <= 4 and len(t1) <= 4)
                ):
                    glued.append(candidate)
                    i += 2
                    continue

        glued.append(t0)
        i += 1

    return glued


_STREAM_LINE_RE = re.compile(
    r"^\s*(?:(?P<t>\d+(?:\.\d+)?)s\s+)?emit=(?P<emit>\d+)\s+rx=(?P<rx>.+?)\s*$"
)


def _parse_stream_line(line: str) -> tuple[float | None, int | None, str]:
    m = _STREAM_LINE_RE.match(line)
    if m is None:
        return None, None, line.strip()
    t_s: float | None
    if m.group("t") is None:
        t_s = None
    else:
        t_s = float(m.group("t"))
    emit = int(m.group("emit"))
    rx_raw = str(m.group("rx")).strip()
    if rx_raw.startswith(("'", '"')):
        try:
            rx = str(ast.literal_eval(rx_raw))
        except Exception:
            rx = rx_raw.strip("'\"")
    else:
        rx = rx_raw
    return t_s, emit, rx


@dataclass(frozen=True, slots=True)
class StreamQsoEvent:
    t_s: float | None
    emit: int | None
    qso: dict[str, str]


class SemanticStreamProcessor:
    def __init__(self, *, keep_last_lines: int = 8) -> None:
        self._keep_last_lines = int(keep_last_lines)
        self._lines: deque[tuple[float | None, int | None, str]] = deque()
        self._seen: set[tuple[str, str]] = set()

    def feed(self, raw_line: str) -> list[StreamQsoEvent]:
        t_s, emit, rx = _parse_stream_line(raw_line)
        rx = rx.replace("'", " ")
        self._lines.append((t_s, emit, rx))
        while len(self._lines) > self._keep_last_lines:
            self._lines.popleft()

        stitched = "\n".join(
            f"{(t or 0.0):7.1f}s emit={e or 0} rx={r!r}" for t, e, r in self._lines
        )
        extracted = clean_and_extract_qso(stitched)

        out: list[StreamQsoEvent] = []
        for qso in extracted:
            key = (qso["callsign"], qso["zone"])
            if key in self._seen:
                continue
            self._seen.add(key)
            out.append(StreamQsoEvent(t_s=t_s, emit=emit, qso=qso))
        return out
