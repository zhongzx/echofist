from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from echofist.core.callsign_prefix_rules import (
    detect_dxcc_entity,
    normalize_callsign_token,
)


def clean_and_extract_qso(raw_text: str) -> list[dict[str, str]]:
    content = _extract_rx_payload(raw_text)
    tokens = _tokenize_with_spans(content)
    tokens = _filter_noise_tokens(tokens)
    tokens = _glue_callsign_fragments(tokens)

    results: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    i = 0
    while i < len(tokens):
        token = tokens[i].token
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
            if report is None and _is_report_token(t.token):
                report = t.token
                continue
            if zone is None and _is_zone_token(t.token):
                zone = t.token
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


@dataclass(frozen=True, slots=True)
class TokenSpan:
    token: str
    start: int
    end: int


def _tokenize_with_spans(text: str) -> list[TokenSpan]:
    out: list[TokenSpan] = []
    for m in re.finditer(r"\S+", text):
        raw = m.group(0)
        tok = normalize_callsign_token(raw)
        if not tok:
            continue
        out.append(TokenSpan(token=tok, start=int(m.start()), end=int(m.end())))
    return out


def _filter_noise_tokens(tokens: list[TokenSpan]) -> list[TokenSpan]:
    out: list[TokenSpan] = []
    for t in tokens:
        tok = t.token
        if len(tok) == 1 and tok in {"E", "T", "I"}:
            continue
        if len(tok) == 2 and all(ch in {"E", "T", "I"} for ch in tok):
            continue
        out.append(t)
    return out


def _glue_callsign_fragments(tokens: list[TokenSpan]) -> list[TokenSpan]:
    glued: list[TokenSpan] = []
    i = 0
    while i < len(tokens):
        t0 = tokens[i]
        if i + 1 < len(tokens):
            t1 = tokens[i + 1]
            if (
                not _is_report_token(t0.token)
                and not _is_report_token(t1.token)
                and not _is_zone_token(t0.token)
                and not _is_zone_token(t1.token)
                and "/" not in t0.token
                and "/" not in t1.token
            ):
                candidate = t0.token + t1.token
                if (
                    _is_callsign_shape(candidate)
                    and detect_dxcc_entity(candidate) is not None
                    and (len(t0.token) <= 4 and len(t1.token) <= 4)
                ):
                    glued.append(TokenSpan(token=candidate, start=t0.start, end=t1.end))
                    i += 2
                    continue

        glued.append(t0)
        i += 1

    return glued


_STREAM_LINE_RE = re.compile(
    r"^\s*"
    r"(?:(?P<t>\d+(?:\.\d+)?)s\s+)?"
    r"emit=(?P<emit>\d+)\s+"
    r"(?:offset_end=(?P<off>\d+)\s+)?"
    r"rx=(?P<rx>.+?)\s*$"
)


def _parse_stream_line(line: str) -> tuple[float | None, int | None, int | None, str]:
    m = _STREAM_LINE_RE.match(line)
    if m is None:
        return None, None, None, line.strip()
    t_s: float | None
    if m.group("t") is None:
        t_s = None
    else:
        t_s = float(m.group("t"))
    emit = int(m.group("emit"))
    offset_end: int | None
    if m.group("off") is None:
        offset_end = None
    else:
        offset_end = int(m.group("off"))
    rx_raw = str(m.group("rx")).strip()
    if rx_raw.startswith(("'", '"')):
        try:
            rx = str(ast.literal_eval(rx_raw))
        except Exception:
            rx = rx_raw.strip("'\"")
    else:
        rx = rx_raw
    return t_s, emit, offset_end, rx


@dataclass(frozen=True, slots=True)
class QsoCandidate:
    qso: dict[str, str]
    boundary_risky: bool


@dataclass(frozen=True, slots=True)
class StreamQsoEvent:
    t_s: float | None
    emit: int | None
    offset_end: int | None
    qso: dict[str, str]


class SemanticStreamProcessor:
    def __init__(
        self,
        *,
        rx_window_chars: int = 96,
        stable_emits: int = 2,
        boundary_guard_chars: int = 3,
    ) -> None:
        self._rx_window_chars = int(rx_window_chars)
        self._stable_emits = int(stable_emits)
        self._boundary_guard_chars = int(boundary_guard_chars)

        self._committed: set[tuple[str, str]] = set()
        self._streak: dict[tuple[str, str], tuple[int, int]] = {}
        self._internal_emit = 0

    def feed(self, raw_line: str) -> list[StreamQsoEvent]:
        t_s, emit, offset_end, rx = _parse_stream_line(raw_line)
        rx = rx.replace("'", " ")
        rx = rx[-max(1, self._rx_window_chars) :]
        if emit is None:
            self._internal_emit += 1
            emit = self._internal_emit

        candidates = _extract_qso_candidates(
            rx,
            boundary_guard_chars=self._boundary_guard_chars,
        )
        out: list[StreamQsoEvent] = []
        for cand in candidates:
            qso = cand.qso
            key = (qso["callsign"], qso["zone"])
            if key in self._committed:
                continue
            if cand.boundary_risky:
                continue

            prev = self._streak.get(key)
            if prev is None:
                self._streak[key] = (int(emit), 1)
                continue

            last_emit, streak = prev
            if int(last_emit) == int(emit) - 1:
                streak += 1
            else:
                streak = 1
            self._streak[key] = (int(emit), int(streak))

            if streak < self._stable_emits:
                continue

            self._committed.add(key)
            out.append(
                StreamQsoEvent(
                    t_s=t_s,
                    emit=int(emit),
                    offset_end=offset_end,
                    qso=qso,
                )
            )
        return out


def _extract_qso_candidates(
    text: str,
    *,
    boundary_guard_chars: int,
) -> list[QsoCandidate]:
    tokens = _tokenize_with_spans(text)
    tokens = _filter_noise_tokens(tokens)
    tokens = _glue_callsign_fragments(tokens)

    n = len(text)
    guard = max(0, int(boundary_guard_chars))
    boundary_at = max(0, n - guard)

    out: list[QsoCandidate] = []
    seen: set[tuple[str, str]] = set()
    for i in range(len(tokens)):
        cand = _candidate_from_anchor(
            tokens=tokens,
            i=i,
            boundary_at=boundary_at,
            guard=guard,
        )
        if cand is None:
            continue
        key = (cand.qso["callsign"], cand.qso["zone"])
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)

    return out


def _candidate_from_anchor(
    *,
    tokens: list[TokenSpan],
    i: int,
    boundary_at: int,
    guard: int,
) -> QsoCandidate | None:
    t0 = tokens[i]
    if _is_report_token(t0.token) or _is_zone_token(t0.token):
        return None
    if not _is_callsign_shape(t0.token):
        return None
    entity = detect_dxcc_entity(t0.token)
    if entity is None:
        return None

    report, report_end, zone, zone_end = _find_report_and_zone(tokens=tokens, i=i)
    if zone is None:
        return None
    if report is None:
        report = "5NN"

    boundary_risky = _is_boundary_risky(
        callsign_end=t0.end,
        report_end=report_end,
        zone_end=zone_end,
        boundary_at=boundary_at,
        guard=guard,
    )
    return QsoCandidate(
        qso={
            "callsign": t0.token,
            "entity": entity,
            "report": report,
            "zone": zone,
        },
        boundary_risky=boundary_risky,
    )


def _find_report_and_zone(
    *,
    tokens: list[TokenSpan],
    i: int,
) -> tuple[str | None, int, str | None, int]:
    report: str | None = None
    report_end = 0
    zone: str | None = None
    zone_end = 0
    for t in tokens[i + 1 : i + 6]:
        if report is None and _is_report_token(t.token):
            report = t.token
            report_end = int(t.end)
            continue
        if zone is None and _is_zone_token(t.token):
            zone = t.token
            zone_end = int(t.end)
            continue
        if report is not None and zone is not None:
            break
    return report, report_end, zone, zone_end


def _is_boundary_risky(
    *,
    callsign_end: int,
    report_end: int,
    zone_end: int,
    boundary_at: int,
    guard: int,
) -> bool:
    if guard <= 0:
        return False
    return (
        int(callsign_end) >= int(boundary_at)
        or int(zone_end) >= int(boundary_at)
        or int(report_end) >= int(boundary_at)
    )
