from __future__ import annotations

import re
from pathlib import Path

from echofist.core.callsign_prefix_rules import (
    detect_dxcc_entity,
    normalize_callsign_token,
)


def clean_and_extract_qso(raw_text: str) -> list[dict[str, str]]:
    """
    TODO: 由大佬编写核心语义清洗逻辑
    输入带噪的原始解码文本，利用 DXCC 数据库与正则清洗，输出结构化的 QSO 数据
    """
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


def _read_test_raw_rx_text() -> str:
    fixture_path = Path(__file__).parent / "fixtures" / "test_raw_rx.txt"
    return fixture_path.read_text(encoding="utf-8", errors="replace")


def test_raw_rx_fixture_is_readable() -> None:
    raw = _read_test_raw_rx_text()
    assert raw.strip() != ""
    assert "BY8AC" in raw


def test_dxcc_detects_known_callsigns_from_fixture() -> None:
    raw = _read_test_raw_rx_text()
    assert detect_dxcc_entity("BY8AC") == "China"
    assert detect_dxcc_entity("3D2SP") in {"Fiji", "Republic of Fiji"}
    assert "BY8AC" in raw
    assert "3D2SP" in raw


def test_dxcc_detects_common_prefixes() -> None:
    assert detect_dxcc_entity("K1ABC") == "United States of America"
    assert detect_dxcc_entity("W7AAA") == "United States of America"
    assert detect_dxcc_entity("GB0AAA") == "United Kingdom"
    assert detect_dxcc_entity("F1AAA") == "France"


def test_clean_and_extract_qso_is_stubbed() -> None:
    raw = _read_test_raw_rx_text()
    qsos = clean_and_extract_qso(raw)
    assert isinstance(qsos, list)
    assert any(
        qso.get("callsign") == "BY8AC" and qso.get("zone") == "32" for qso in qsos
    )
    assert any(
        qso.get("callsign") == "3D2SP" and qso.get("zone") == "32" for qso in qsos
    )
