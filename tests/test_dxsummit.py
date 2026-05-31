from __future__ import annotations

from echofist.core.dxsummit import (
    normalize_spots,
    parse_spot_frequency_mhz,
    pick_frequency_candidates_mhz,
    spots_from_payload,
)


def test_parse_spot_frequency_mhz_khz() -> None:
    assert parse_spot_frequency_mhz(7023.0) == 7.023
    assert parse_spot_frequency_mhz("14023.5") == 14.0235


def test_parse_spot_frequency_mhz_mhz() -> None:
    assert parse_spot_frequency_mhz(7.023) == 7.023


def test_parse_spot_frequency_mhz_invalid() -> None:
    assert parse_spot_frequency_mhz(None) is None
    assert parse_spot_frequency_mhz("x") is None
    assert parse_spot_frequency_mhz(0) is None
    assert parse_spot_frequency_mhz(-1) is None


def test_spots_from_payload_filters_dx_call() -> None:
    payload = [
        {"dx_call": "DP0POL", "frequency": 7023, "time": "2026-01-01T00:00:00Z"},
        {"dx_call": "K1ABC", "frequency": 7025, "time": "2026-01-01T00:00:01Z"},
    ]
    raw = spots_from_payload(payload, dx_call="dp0pol")
    assert len(raw) == 1
    assert raw[0]["dx_call"] == "DP0POL"


def test_normalize_and_pick_candidates() -> None:
    payload = {
        "spots": [
            {
                "dx_call": "DP0POL",
                "de_call": "BG6AAA",
                "dx_country": "Antarctica",
                "info": "CQ Loud",
                "frequency": 7023.0,
                "time": "2026-01-01T00:00:00Z",
                "mode": "CW",
            },
            {
                "dx_call": "DP0POL",
                "de_call": "BG6BBB",
                "dx_country": "Antarctica",
                "info": "still here",
                "frequency": 7023.0,
                "time": "2026-01-01T00:00:01Z",
                "mode": "CW",
            },
            {
                "dx_call": "K1ABC",
                "de_call": "BG6CCC",
                "dx_country": "USA",
                "info": "",
                "frequency": 14023.5,
                "time": "2026-01-01T00:00:02Z",
                "mode": "CW",
            },
        ]
    }
    raw = spots_from_payload(payload, dx_call=None)
    spots = normalize_spots(raw, max_count=50)
    assert len(spots) == 3

    freqs = pick_frequency_candidates_mhz(spots, max_freqs=10)
    assert freqs == [7.023, 14.0235]
