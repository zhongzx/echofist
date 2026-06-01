from __future__ import annotations

import csv
import gzip
import ipaddress
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import TypeVar
from urllib.error import URLError
from urllib.request import Request, urlopen

from echofist.config import ConfigManager


@dataclass(frozen=True, slots=True)
class IpGeoRecord:
    ip_from: int
    ip_to: int
    country_code: str | None
    country_name: str | None
    region: str | None
    city: str | None
    latitude: float | None
    longitude: float | None
    source: str
    updated_ts: int


def default_ip2geo_path() -> Path:
    config_file = ConfigManager.get_default_config_file()
    return config_file.parent / "ip2geo.sqlite3"


def dbip_attribution_text() -> str:
    return "IP Geolocation by DB-IP (https://db-ip.com)"


def dbip_city_lite_download_page_url() -> str:
    return "https://db-ip.com/db/download/ip-to-city-lite"


_DBIP_CITY_LITE_CSV_GZ_URL_RE = re.compile(
    r"https://download\.db-ip\.com/free/dbip-city-lite-\d{4}-\d{2}\.csv\.gz"
)


def resolve_latest_dbip_city_lite_csv_gz_url(*, timeout_seconds: float = 15.0) -> str:
    html = _http_get_text(
        dbip_city_lite_download_page_url(),
        timeout_seconds=timeout_seconds,
    )
    m = _DBIP_CITY_LITE_CSV_GZ_URL_RE.search(html)
    if m is None:
        raise RuntimeError("无法解析 DB-IP City Lite CSV 下载链接")
    return str(m.group(0))


def download_url_to_file(
    url: str,
    *,
    dest_path: Path,
    overwrite: bool = False,
    timeout_seconds: float = 60.0,
    chunk_bytes: int = 1024 * 1024,
    progress_callback: Callable[[int, int | None], None] | None = None,
) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() and not overwrite:
        return dest_path
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    req = Request(
        url=str(url),
        headers={"User-Agent": "EchoFist/0.x (ip2geo downloader)"},
        method="GET",
    )
    try:
        with urlopen(req, timeout=float(timeout_seconds)) as resp:
            length_header = resp.headers.get("Content-Length")
            total_bytes: int | None = None
            if length_header is not None:
                try:
                    total_bytes = int(length_header)
                except ValueError:
                    total_bytes = None

            written = 0
            with open(tmp_path, "wb") as out:
                while True:
                    chunk = resp.read(int(chunk_bytes))
                    if not chunk:
                        break
                    out.write(chunk)
                    written += len(chunk)
                    if progress_callback is not None:
                        progress_callback(int(written), total_bytes)
    except URLError as e:
        raise RuntimeError(f"下载失败: {url}") from e
    if dest_path.exists():
        dest_path.unlink()
    tmp_path.rename(dest_path)
    return dest_path


def _http_get_text(url: str, *, timeout_seconds: float) -> str:
    req = Request(
        url=str(url),
        headers={"User-Agent": "EchoFist/0.x (ip2geo downloader)"},
        method="GET",
    )
    try:
        with urlopen(req, timeout=float(timeout_seconds)) as resp:
            body = resp.read()
    except URLError as e:
        raise RuntimeError(f"请求失败: {url}") from e
    return body.decode("utf-8", errors="replace")


def _now_ts() -> int:
    return int(time.time())


def ipv4_to_int(ip: str) -> int:
    addr = ipaddress.ip_address(str(ip).strip())
    if addr.version != 4:
        raise ValueError("仅支持 IPv4")
    return int(addr)


def _pick_first(row: dict[str, str], keys: Sequence[str]) -> str | None:
    for k in keys:
        v = row.get(k)
        if v is None:
            continue
        v2 = str(v).strip()
        if v2:
            return v2
    return None


def _as_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


T = TypeVar("T")


def _iter_chunks(items: Iterable[T], *, chunk_size: int) -> Iterator[list[T]]:
    chunk: list[T] = []
    for it in items:
        chunk.append(it)
        if len(chunk) >= chunk_size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


class Ip2GeoDatabase:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or default_ip2geo_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._path))
        self._conn.row_factory = sqlite3.Row
        self._last_ip: int | None = None
        self._last_source: str | None = None
        self._last_result: IpGeoRecord | None = None
        self._init_schema()

    @property
    def path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ip_ranges (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ip_from INTEGER NOT NULL,
              ip_to INTEGER NOT NULL,
              country_code TEXT,
              country_name TEXT,
              region TEXT,
              city TEXT,
              latitude REAL,
              longitude REAL,
              source TEXT NOT NULL,
              updated_ts INTEGER NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS meta (
              key TEXT PRIMARY KEY,
              value TEXT NOT NULL,
              updated_ts INTEGER NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS imports (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts INTEGER NOT NULL,
              source TEXT NOT NULL,
              url TEXT NOT NULL,
              file_name TEXT NOT NULL,
              rows INTEGER NOT NULL,
              download_ms REAL,
              import_ms REAL
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ip_ranges_ip_to ON ip_ranges(ip_to)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ip_ranges_source_ip_to "
            "ON ip_ranges(source, ip_to)"
        )
        self._conn.commit()

    def get_meta(self, key: str) -> str | None:
        cur = self._conn.cursor()
        row = cur.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def set_meta(self, key: str, value: str) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO meta(key, value, updated_ts)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE
            SET value=excluded.value, updated_ts=excluded.updated_ts
            """,
            (str(key), str(value), _now_ts()),
        )
        self._conn.commit()

    def record_import(
        self,
        *,
        source: str,
        url: str,
        file_name: str,
        rows: int,
        download_ms: float | None,
        import_ms: float | None,
    ) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO imports(
              ts, source, url, file_name, rows, download_ms, import_ms
            )
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _now_ts(),
                str(source),
                str(url),
                str(file_name),
                int(rows),
                None if download_ms is None else float(download_ms),
                None if import_ms is None else float(import_ms),
            ),
        )
        self._conn.commit()

    def reset(self, *, source: str | None = None) -> int:
        cur = self._conn.cursor()
        if source is None:
            n = cur.execute("DELETE FROM ip_ranges").rowcount
        else:
            n = cur.execute("DELETE FROM ip_ranges WHERE source=?", (source,)).rowcount
        self._conn.commit()
        return int(n)

    def import_dbip_csv(
        self,
        *,
        csv_path: Path,
        source: str = "dbip-lite",
        updated_ts: int | None = None,
        replace: bool = True,
        chunk_size: int = 20_000,
        progress_callback: Callable[[int], None] | None = None,
    ) -> int:
        if updated_ts is None:
            updated_ts = _now_ts()
        if replace:
            self.reset(source=source)

        cur = self._conn.cursor()
        cur.execute("PRAGMA synchronous=OFF")
        cur.execute("PRAGMA journal_mode=OFF")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("DROP INDEX IF EXISTS idx_ip_ranges_ip_to")
        cur.execute("DROP INDEX IF EXISTS idx_ip_ranges_source_ip_to")

        rows = _read_dbip_csv_rows(csv_path)
        inserts = (
            (
                r.ip_from,
                r.ip_to,
                r.country_code,
                r.country_name,
                r.region,
                r.city,
                r.latitude,
                r.longitude,
                source,
                int(updated_ts),
            )
            for r in rows
        )

        total = 0
        try:
            cur.execute("BEGIN")
            try:
                for chunk in _iter_chunks(inserts, chunk_size=int(chunk_size)):
                    cur.executemany(
                        """
                        INSERT INTO ip_ranges(
                          ip_from, ip_to, country_code, country_name, region, city,
                          latitude, longitude, source, updated_ts
                        )
                        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        chunk,
                    )
                    total += len(chunk)
                    if progress_callback is not None:
                        progress_callback(int(total))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        finally:
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_ip_ranges_ip_to ON ip_ranges(ip_to)"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_ip_ranges_source_ip_to "
                "ON ip_ranges(source, ip_to)"
            )
            self._conn.commit()
        return int(total)

    def lookup_ipv4(self, ip: str, *, source: str | None = None) -> IpGeoRecord | None:
        ip_int = ipv4_to_int(ip)
        if self._last_ip == ip_int and self._last_source == source:
            return self._last_result
        cur = self._conn.cursor()
        if source is None:
            row = cur.execute(
                """
                SELECT ip_from, ip_to, country_code, country_name, region, city,
                       latitude, longitude, source, updated_ts
                FROM ip_ranges
                WHERE ip_to >= ?
                ORDER BY ip_to ASC
                LIMIT 1
                """,
                (ip_int,),
            ).fetchone()
        else:
            row = cur.execute(
                """
                SELECT ip_from, ip_to, country_code, country_name, region, city,
                       latitude, longitude, source, updated_ts
                FROM ip_ranges
                WHERE source=? AND ip_to >= ?
                ORDER BY ip_to ASC
                LIMIT 1
                """,
                (source, ip_int),
            ).fetchone()
        if row is None:
            self._last_ip = ip_int
            self._last_source = source
            self._last_result = None
            return None
        ip_from = int(row["ip_from"])
        ip_to = int(row["ip_to"])
        if ip_from <= ip_int <= ip_to:
            country_code = (
                str(row["country_code"]) if row["country_code"] is not None else None
            )
            country_name = (
                str(row["country_name"]) if row["country_name"] is not None else None
            )
            region = str(row["region"]) if row["region"] is not None else None
            city = str(row["city"]) if row["city"] is not None else None
            latitude = float(row["latitude"]) if row["latitude"] is not None else None
            longitude = (
                float(row["longitude"]) if row["longitude"] is not None else None
            )
            rec = IpGeoRecord(
                ip_from=ip_from,
                ip_to=ip_to,
                country_code=country_code,
                country_name=country_name,
                region=region,
                city=city,
                latitude=latitude,
                longitude=longitude,
                source=str(row["source"]),
                updated_ts=int(row["updated_ts"]),
            )
            self._last_ip = ip_int
            self._last_source = source
            self._last_result = rec
            return rec

        self._last_ip = ip_int
        self._last_source = source
        self._last_result = None
        return None

    def stats(self) -> dict[str, int]:
        cur = self._conn.cursor()
        row = cur.execute("SELECT COUNT(1) AS n FROM ip_ranges").fetchone()
        total = int(row["n"]) if row is not None else 0
        row2 = cur.execute(
            "SELECT COUNT(DISTINCT source) AS n FROM ip_ranges"
        ).fetchone()
        sources = int(row2["n"]) if row2 is not None else 0
        return {"rows": int(total), "sources": int(sources)}


@dataclass(frozen=True, slots=True)
class _DbIpRow:
    ip_from: int
    ip_to: int
    country_code: str | None
    country_name: str | None
    region: str | None
    city: str | None
    latitude: float | None
    longitude: float | None


def _read_dbip_csv_rows(csv_path: Path) -> Iterator[_DbIpRow]:
    fp: TextIOWrapper | None = None
    try:
        if csv_path.suffix.lower() == ".gz":
            fp = gzip.open(csv_path, "rt", encoding="utf-8", newline="")
        else:
            fp = open(csv_path, encoding="utf-8", newline="")
        reader = csv.reader(fp)
        first = next(reader, None)
        if first is None:
            return

        first0 = str(first[0]).strip() if first else ""
        looks_header = first0.lower() in {"start_ip", "ip_from", "ip_start", "begin_ip"}

        if looks_header:
            header = [str(x).strip() for x in first]
            dict_reader = csv.DictReader(fp, fieldnames=header)
            yield from _read_dbip_dict_rows(dict_reader)
            return

        rec0 = _parse_dbip_positional_row(first)
        if rec0 is not None:
            yield rec0
        for row in reader:
            rec = _parse_dbip_positional_row(row)
            if rec is not None:
                yield rec
    finally:
        if fp is not None:
            fp.close()


def _read_dbip_dict_rows(reader: csv.DictReader[str]) -> Iterator[_DbIpRow]:
    start_keys = ("start_ip", "ip_start", "ip_from", "ip_begin", "ip_start_address")
    end_keys = ("end_ip", "ip_end", "ip_to", "ip_finish", "ip_end_address")
    country_code_keys = ("country_code", "country")
    country_name_keys = ("country_name",)
    region_keys = ("stateprov", "region", "region_name", "state", "state1")
    city_keys = ("city", "city_name")
    lat_keys = ("latitude", "lat")
    lon_keys = ("longitude", "lon", "lng")

    for raw in reader:
        start_ip = _pick_first(raw, start_keys)
        end_ip = _pick_first(raw, end_keys)
        if start_ip is None or end_ip is None:
            continue

        ip_from = ipv4_to_int(start_ip)
        ip_to = ipv4_to_int(end_ip)
        if ip_from > ip_to:
            continue

        country_code = _pick_first(raw, country_code_keys)
        country_name = _pick_first(raw, country_name_keys)
        region = _pick_first(raw, region_keys)
        city = _pick_first(raw, city_keys)
        latitude = _as_float(_pick_first(raw, lat_keys))
        longitude = _as_float(_pick_first(raw, lon_keys))

        yield _DbIpRow(
            ip_from=ip_from,
            ip_to=ip_to,
            country_code=country_code,
            country_name=country_name,
            region=region,
            city=city,
            latitude=latitude,
            longitude=longitude,
        )


def _parse_dbip_positional_row(row: Sequence[str]) -> _DbIpRow | None:
    try:
        if len(row) < 2:
            return None
        start_ip = str(row[0]).strip()
        end_ip = str(row[1]).strip()
        ip_from = ipv4_to_int(start_ip)
        ip_to = ipv4_to_int(end_ip)
        if ip_from > ip_to:
            return None

        country_code = (
            str(row[3]).strip() if len(row) > 3 and str(row[3]).strip() else None
        )
        region = str(row[4]).strip() if len(row) > 4 and str(row[4]).strip() else None
        city = str(row[5]).strip() if len(row) > 5 and str(row[5]).strip() else None
        latitude = _as_float(str(row[6]).strip()) if len(row) > 6 else None
        longitude = _as_float(str(row[7]).strip()) if len(row) > 7 else None

        return _DbIpRow(
            ip_from=ip_from,
            ip_to=ip_to,
            country_code=country_code,
            country_name=None,
            region=region,
            city=city,
            latitude=latitude,
            longitude=longitude,
        )
    except ValueError:
        return None
