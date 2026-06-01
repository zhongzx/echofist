from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Literal, TypedDict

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
        text = "\n".join(matches)
    else:
        text = raw_text
    return _preprocess_stream_text(text)


_CONTROL_WORDS: tuple[str, ...] = ("CQ", "TEST", "TU", "DE", "QRZ", "73")
_CONTROL_WORDS_RE = re.compile(r"^(?:CQ|TEST|TU|DE|QRZ|73)$")


def _preprocess_stream_text(text: str) -> str:
    s = str(text)
    s = re.sub(r"\b(5NN|599)([A-Z0-9]{4,})\b", r"\1 \2", s)
    for _ in range(2):
        s = re.sub(r"\b(CQ|TEST|TU|DE|QRZ)([A-Z0-9]{3,})\b", r"\1 \2", s)
    return s


def _is_control_token(token: str) -> bool:
    return _CONTROL_WORDS_RE.match(token) is not None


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
        if _is_control_token(tok):
            out.append(TokenSpan(token=tok, start=int(m.start()), end=int(m.end())))
            continue
        if len(tok) >= 7 and (tok.startswith("5NN") or tok.startswith("599")):
            head = tok[:3]
            tail = tok[3:]
            out.append(
                TokenSpan(
                    token=head,
                    start=int(m.start()),
                    end=int(m.start()) + 3,
                )
            )
            out.append(
                TokenSpan(
                    token=tail,
                    start=int(m.start()) + 3,
                    end=int(m.end()),
                )
            )
            continue
        if len(tok) >= 6 and any(tok.startswith(w) for w in _CONTROL_WORDS):
            for w in _CONTROL_WORDS:
                if tok.startswith(w) and len(tok) > len(w):
                    a = w
                    b = tok[len(w) :]
                    out.append(
                        TokenSpan(
                            token=a,
                            start=int(m.start()),
                            end=int(m.start()) + len(a),
                        )
                    )
                    out.append(
                        TokenSpan(
                            token=b,
                            start=int(m.start()) + len(a),
                            end=int(m.end()),
                        )
                    )
                    break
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
                not _is_control_token(t0.token)
                and not _is_control_token(t1.token)
                and not _is_report_token(t0.token)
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
    kind: Literal["QSO_LOG"]
    t_s: float | None
    emit: int | None
    offset_end: int | None
    qso: dict[str, str]


@dataclass(frozen=True, slots=True)
class StreamCqSpotEvent:
    kind: Literal["CQ_SPOT"]
    t_s: float | None
    emit: int | None
    offset_end: int | None
    callsign: str
    entity: str | None


TokenSyntax = Literal["DIGIT", "ALPHA", "ALNUM", "OTHER"]

SemanticRole = Literal[
    "CALLSIGN",
    "CONTROL",
    "REPORT",
    "EXCHANGE",
    "FRAGMENT",
]

SemanticSubRole = Literal[
    "FULL_CALLSIGN",
    "CQ_TEST",
    "THANKS",
    "CLOSING",
    "SIGNAL_REPORT",
    "CQ_ZONE",
    "SERIAL_NUM",
    "CALLSIGN_PART",
    "PREFIX_MATCH",
]


class TokenSemantic(TypedDict):
    role: SemanticRole
    sub_role: SemanticSubRole
    confidence: float


class TokenPayload(TypedDict):
    token: str
    syntax: TokenSyntax
    semantic: list[TokenSemantic]
    start: int
    end: int
    abs_start: int | None
    abs_end: int | None
    entity: str | None


@dataclass(frozen=True, slots=True)
class StreamTokensEvent:
    kind: Literal["TOKENS"]
    t_s: float | None
    emit: int | None
    offset_end: int | None
    tokens: list[TokenPayload]


StreamEvent = StreamTokensEvent | StreamQsoEvent | StreamCqSpotEvent


class TokenExtractor:
    def __init__(
        self,
        *,
        rx_window_chars: int = 96,
        stable_emits: int = 2,
        boundary_guard_chars: int = 3,
        running_station: str | None = None,
        dedup_window_chars: int = 256,
    ) -> None:
        self._rx_window_chars = int(rx_window_chars)
        self._stable_emits = int(stable_emits)
        self._boundary_guard_chars = int(boundary_guard_chars)
        self._dedup_window_chars = int(dedup_window_chars)

        self._committed: set[tuple[str, str]] = set()
        self._streak: dict[tuple[str, str], tuple[int, int]] = {}
        self._internal_emit = 0
        self._running_station = (
            normalize_callsign_token(running_station) if running_station else None
        )
        self._host_counts: dict[str, int] = {}
        self._recent_commits: list[tuple[int, str, str]] = []

    def feed(self, raw_line: str) -> list[StreamEvent]:
        t_s, emit, offset_end, rx = _parse_stream_line(raw_line)
        rx = rx.replace("'", " ")
        rx = rx[-max(1, self._rx_window_chars) :]
        if emit is None:
            self._internal_emit += 1
            emit = self._internal_emit

        out: list[StreamEvent] = []
        out.append(
            StreamTokensEvent(
                kind="TOKENS",
                t_s=t_s,
                emit=int(emit),
                offset_end=offset_end,
                tokens=_extract_tokens_payload(rx=rx, offset_end=offset_end),
            )
        )
        for spot in _extract_cq_spots(rx):
            if self._running_station is None:
                self._host_counts[spot] = int(self._host_counts.get(spot, 0)) + 1
                if int(self._host_counts[spot]) >= 3:
                    self._running_station = spot
            out.append(
                StreamCqSpotEvent(
                    kind="CQ_SPOT",
                    t_s=t_s,
                    emit=int(emit),
                    offset_end=offset_end,
                    callsign=spot,
                    entity=detect_dxcc_entity(spot),
                )
            )

        candidates = _extract_qso_candidates(
            rx,
            boundary_guard_chars=self._boundary_guard_chars,
        )

        for cand in candidates:
            qso = cand.qso
            key = (qso["callsign"], qso["zone"])
            if self._running_station and qso["callsign"] == self._running_station:
                continue
            key = self._maybe_upgrade_dedup(key=key, offset_end=offset_end)
            if key in self._committed:
                continue
            if cand.boundary_risky:
                continue

            prev = self._streak.get(key)
            if prev is None:
                self._streak[key] = (int(emit), 1)
                if self._stable_emits > 1:
                    continue
                self._committed.add(key)
                self._remember_commit(key=key, offset_end=offset_end)
                if key[0] != qso["callsign"]:
                    qso = dict(qso)
                    qso["callsign"] = key[0]
                out.append(
                    StreamQsoEvent(
                        kind="QSO_LOG",
                        t_s=t_s,
                        emit=int(emit),
                        offset_end=offset_end,
                        qso=qso,
                    )
                )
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
            self._remember_commit(key=key, offset_end=offset_end)
            if key[0] != qso["callsign"]:
                qso = dict(qso)
                qso["callsign"] = key[0]
            out.append(
                StreamQsoEvent(
                    kind="QSO_LOG",
                    t_s=t_s,
                    emit=int(emit),
                    offset_end=offset_end,
                    qso=qso,
                )
            )
        return out

    def _remember_commit(self, *, key: tuple[str, str], offset_end: int | None) -> None:
        if offset_end is None:
            return
        self._recent_commits.append((int(offset_end), key[0], key[1]))
        max_keep = max(8, int(self._dedup_window_chars) // 8)
        while len(self._recent_commits) > max_keep:
            self._recent_commits.pop(0)

    def _maybe_upgrade_dedup(
        self,
        *,
        key: tuple[str, str],
        offset_end: int | None,
    ) -> tuple[str, str]:
        if offset_end is None:
            return key
        zone = key[1]
        a = key[0]
        for off, callsign, z in reversed(self._recent_commits):
            if z != zone:
                continue
            if int(offset_end) - int(off) > int(self._dedup_window_chars):
                break
            b = callsign
            if _is_similar_callsign(a, b):
                return (a if len(a) >= len(b) else b, zone)
        return key


SemanticStreamProcessor = TokenExtractor


def _extract_tokens_payload(*, rx: str, offset_end: int | None) -> list[TokenPayload]:
    base: int | None
    if offset_end is None:
        base = None
    else:
        base = int(offset_end) - len(rx)

    spans = _tokenize_with_spans(rx)
    spans = _filter_noise_tokens(spans)
    out: list[TokenPayload] = []
    for t in spans:
        syntax = _classify_token_syntax(t.token)
        semantic = _semantic_candidates(t.token)
        entity: str | None = None
        if any(c["role"] in {"CALLSIGN", "FRAGMENT"} for c in semantic):
            entity = _safe_detect_entity(t.token)
        abs_start: int | None
        abs_end: int | None
        if base is None:
            abs_start = None
            abs_end = None
        else:
            abs_start = int(base) + int(t.start)
            abs_end = int(base) + int(t.end)
        out.append(
            {
                "token": t.token,
                "syntax": syntax,
                "semantic": semantic,
                "start": int(t.start),
                "end": int(t.end),
                "abs_start": abs_start,
                "abs_end": abs_end,
                "entity": entity,
            }
        )
    return out


def _classify_token_syntax(token: str) -> TokenSyntax:
    if token.isdigit():
        return "DIGIT"
    if token.isalpha():
        return "ALPHA"
    if token.isalnum():
        return "ALNUM"
    return "OTHER"


def _semantic_candidates(token: str) -> list[TokenSemantic]:
    candidates: list[TokenSemantic] = []

    if _is_control_token(token):
        if token in {"CQ", "TEST"}:
            candidates.append(
                {"role": "CONTROL", "sub_role": "CQ_TEST", "confidence": 1.0}
            )
            return candidates
        if token == "TU":
            candidates.append(
                {"role": "CONTROL", "sub_role": "THANKS", "confidence": 1.0}
            )
            return candidates
        if token == "73":
            candidates.append(
                {"role": "CONTROL", "sub_role": "CLOSING", "confidence": 1.0}
            )
            return candidates
        candidates.append({"role": "CONTROL", "sub_role": "CQ_TEST", "confidence": 0.7})
        return candidates

    if _is_report_token(token):
        candidates.append(
            {"role": "REPORT", "sub_role": "SIGNAL_REPORT", "confidence": 0.9}
        )
        return candidates

    if token.isdigit():
        if len(token) == 2:
            candidates.append(
                {"role": "EXCHANGE", "sub_role": "CQ_ZONE", "confidence": 0.65}
            )
            candidates.append(
                {"role": "EXCHANGE", "sub_role": "SERIAL_NUM", "confidence": 0.25}
            )
            candidates.append(
                {
                    "role": "FRAGMENT",
                    "sub_role": "CALLSIGN_PART",
                    "confidence": 0.10,
                }
            )
        else:
            candidates.append(
                {"role": "FRAGMENT", "sub_role": "CALLSIGN_PART", "confidence": 0.55}
            )
            candidates.append(
                {"role": "EXCHANGE", "sub_role": "SERIAL_NUM", "confidence": 0.35}
            )
        return _prune_candidates(candidates)

    if _is_callsign_shape(token):
        entity = _safe_detect_entity(token)
        if entity is not None:
            candidates.append(
                {"role": "CALLSIGN", "sub_role": "FULL_CALLSIGN", "confidence": 0.98}
            )
        else:
            candidates.append(
                {"role": "CALLSIGN", "sub_role": "FULL_CALLSIGN", "confidence": 0.75}
            )
        return candidates

    if _is_prefix_fragment_candidate(token):
        entity = _safe_detect_entity(token)
        if entity is not None:
            candidates.append(
                {"role": "FRAGMENT", "sub_role": "PREFIX_MATCH", "confidence": 0.7}
            )
            return candidates

    return candidates


def _prune_candidates(candidates: list[TokenSemantic]) -> list[TokenSemantic]:
    kept = [c for c in candidates if float(c["confidence"]) >= 0.05]
    kept.sort(key=lambda c: float(c["confidence"]), reverse=True)
    return kept[:3]


_USA_PREFIX_RE = re.compile(r"^(?:K|N|W|A[A-L])")


def _safe_detect_entity(callsign: str) -> str | None:
    token = normalize_callsign_token(callsign)
    if not token:
        return None

    entity = detect_dxcc_entity(token)
    if entity is None:
        return None

    if entity == "United States of America" and _USA_PREFIX_RE.match(token) is None:
        return None

    if entity == "European Russia":
        ru = _refine_russia_entity(token)
        if ru is not None:
            return ru

    return entity


def _refine_russia_entity(callsign: str) -> str | None:
    token = normalize_callsign_token(callsign)
    if not token:
        return None
    if not (
        token.startswith("UA")
        or token.startswith("UB")
        or token.startswith("UC")
        or token.startswith("UD")
        or token.startswith("UE")
        or token.startswith("UF")
        or token.startswith("UG")
        or token.startswith("UH")
        or token.startswith("UI")
        or token.startswith("RA")
        or token.startswith("RB")
        or token.startswith("RC")
        or token.startswith("RD")
        or token.startswith("RE")
        or token.startswith("RF")
        or token.startswith("RG")
        or token.startswith("RH")
        or token.startswith("RI")
        or token.startswith("RJ")
        or token.startswith("RK")
        or token.startswith("RL")
        or token.startswith("RM")
        or token.startswith("RN")
        or token.startswith("RO")
        or token.startswith("RP")
        or token.startswith("RQ")
        or token.startswith("RR")
        or token.startswith("RS")
        or token.startswith("RT")
        or token.startswith("RU")
        or token.startswith("RV")
        or token.startswith("RW")
        or token.startswith("RX")
        or token.startswith("RY")
        or token.startswith("RZ")
    ):
        return None

    digit = next((ch for ch in token if ch.isdigit()), None)
    if digit is None:
        return None
    if digit in {"0", "8", "9"}:
        return "Asiatic Russia"
    return "European Russia"


def _is_prefix_fragment_candidate(token: str) -> bool:
    tok = normalize_callsign_token(token)
    if not tok:
        return False
    if not tok.isalnum():
        return False
    if len(tok) == 1:
        return False
    if len(tok) == 2:
        return True
    if len(tok) == 3:
        return any(ch.isdigit() for ch in tok)
    return False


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
        if _is_report_token(t.token) or _is_zone_token(t.token):
            pass
        elif _is_callsign_shape(t.token) and detect_dxcc_entity(t.token) is not None:
            return None, 0, None, 0
        if report is None and _is_report_token(t.token):
            report = t.token
            report_end = int(t.end)
            continue
        if zone is None and _is_zone_token(t.token):
            if report is not None:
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


def _extract_cq_spots(text: str) -> list[str]:
    tokens = _tokenize_with_spans(text)
    tokens = _filter_noise_tokens(tokens)

    out: list[str] = []
    seen: set[str] = set()
    for i, t in enumerate(tokens):
        if t.token not in {"CQ", "TEST"}:
            continue
        for nxt in tokens[i + 1 : i + 4]:
            if not _is_callsign_shape(nxt.token):
                continue
            if detect_dxcc_entity(nxt.token) is None:
                continue
            if nxt.token in seen:
                continue
            seen.add(nxt.token)
            out.append(nxt.token)
            break
    return out


def _is_similar_callsign(a: str, b: str) -> bool:
    if a == b:
        return True
    if a in b or b in a:
        return True
    return _bounded_levenshtein(a, b, max_dist=2) <= 2


def _bounded_levenshtein(a: str, b: str, *, max_dist: int) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > int(max_dist):
        return int(max_dist) + 1
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for j, cb in enumerate(b, start=1):
        cur = [j]
        row_min = j
        for i, ca in enumerate(a, start=1):
            ins = cur[i - 1] + 1
            delete = prev[i] + 1
            sub = prev[i - 1] + (0 if ca == cb else 1)
            v = ins if ins < delete else delete
            if sub < v:
                v = sub
            cur.append(v)
            if v < row_min:
                row_min = v
        if row_min > int(max_dist):
            return int(max_dist) + 1
        prev = cur
    return prev[-1]
