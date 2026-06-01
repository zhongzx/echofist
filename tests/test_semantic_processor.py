from __future__ import annotations

from pathlib import Path

from echofist.core.callsign_prefix_rules import detect_dxcc_entity
from echofist.core.semantic_processor import (
    SemanticStreamProcessor,
    clean_and_extract_qso,
)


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


def test_semantic_stream_processor_emits_qsos_incrementally() -> None:
    raw = _read_test_raw_rx_text()
    proc = SemanticStreamProcessor(
        rx_window_chars=96,
        stable_emits=1,
        boundary_guard_chars=0,
    )
    events = []
    stream = ""
    emit = 0
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        stream += s + " "
        emit += 1
        offset_end = len(stream)
        rx = stream[-96:]
        events.extend(proc.feed(f"emit={emit} offset_end={offset_end} rx={rx!r}"))
    qsos = [ev.qso for ev in events if ev.kind == "QSO_LOG"]
    assert any(
        qso.get("callsign") == "BY8AC" and qso.get("zone") == "32" for qso in qsos
    )
    assert any(
        qso.get("callsign") == "3D2SP" and qso.get("zone") == "32" for qso in qsos
    )
