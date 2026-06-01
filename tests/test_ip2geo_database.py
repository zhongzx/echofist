from __future__ import annotations

from pathlib import Path

import pytest

from echofist.core.ip2geo_database import Ip2GeoDatabase, ipv4_to_int


def _write_csv(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def test_ipv4_to_int_rejects_ipv6() -> None:
    with pytest.raises(ValueError):
        ipv4_to_int("2001:db8::1")


def test_import_and_lookup_dbip_city_like_csv(tmp_path: Path) -> None:
    csv_path = tmp_path / "dbip_city.csv"
    _write_csv(
        csv_path,
        "\n".join(
            [
                (
                    "start_ip,end_ip,country_code,country_name,stateprov,city,"
                    "latitude,longitude"
                ),
                (
                    "1.0.0.0,1.0.0.255,AU,Australia,Queensland,South Brisbane,"
                    "-27.4748,153.017"
                ),
                (
                    "8.8.8.0,8.8.8.255,US,United States,California,Mountain View,"
                    "37.3860,-122.0838"
                ),
            ]
        )
        + "\n",
    )

    db_path = tmp_path / "ip2geo.sqlite3"
    db = Ip2GeoDatabase(path=db_path)
    try:
        inserted = db.import_dbip_csv(
            csv_path=csv_path,
            source="dbip-city",
            replace=True,
        )
        assert inserted == 2

        rec = db.lookup_ipv4("8.8.8.8", source="dbip-city")
        assert rec is not None
        assert rec.country_code == "US"
        assert rec.city == "Mountain View"
        assert rec.region == "California"
        assert rec.latitude is not None and abs(rec.latitude - 37.3860) < 1e-6
        assert rec.longitude is not None and abs(rec.longitude - (-122.0838)) < 1e-6

        rec2 = db.lookup_ipv4("8.8.8.8", source="dbip-city")
        assert rec2 is rec

        assert db.lookup_ipv4("8.8.8.8", source="other-source") is None
        assert db.lookup_ipv4("10.0.0.1", source="dbip-city") is None
    finally:
        db.close()
