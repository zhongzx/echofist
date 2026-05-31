"""DXSummit spots 获取与解析。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import aiohttp


class DxSummitError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DxSpot:
    utc_iso: str
    utc_hhmm: str
    frequency_mhz: float
    dx_call: str
    spotter_call: str
    dx_country: str
    info: str
    mode: str | None


def parse_spot_frequency_mhz(value: Any) -> float | None:
    try:
        f = float(value)
    except Exception:
        return None
    if not (f > 0.0):
        return None
    if f >= 1000.0:
        return f / 1000.0
    return f


def spots_from_payload(
    payload: Any,
    *,
    dx_call: str | None,
) -> list[dict[str, Any]]:
    spots: list[dict[str, Any]]
    if isinstance(payload, list):
        spots = [x for x in payload if isinstance(x, dict)]
    elif isinstance(payload, dict):
        raw = payload.get("spots")
        if isinstance(raw, list):
            spots = [x for x in raw if isinstance(x, dict)]
        else:
            spots = []
    else:
        spots = []

    dx_call_text = str(dx_call).strip() if dx_call is not None else ""
    if dx_call_text:
        want = dx_call_text.upper()
        spots = [s for s in spots if str(s.get("dx_call", "")).upper() == want]
    return spots


def normalize_spots(
    raw_spots: list[dict[str, Any]],
    *,
    max_count: int,
) -> list[DxSpot]:
    out: list[DxSpot] = []
    for s in raw_spots[: max(0, int(max_count))]:
        freq_mhz = parse_spot_frequency_mhz(s.get("frequency"))
        if freq_mhz is None:
            continue
        if not (1.8 <= float(freq_mhz) <= 30.0):
            continue

        iso = str(s.get("time", "") or "")
        utc_hhmm = (
            iso[11:16] if len(iso) >= 16 and "T" in iso else (iso[:5] if iso else "?")
        )
        out.append(
            DxSpot(
                utc_iso=iso,
                utc_hhmm=utc_hhmm,
                frequency_mhz=float(freq_mhz),
                dx_call=str(s.get("dx_call", "") or ""),
                spotter_call=str(s.get("de_call", "") or ""),
                dx_country=str(s.get("dx_country", "") or ""),
                info=str(s.get("info", "") or ""),
                mode=str(s.get("mode")) if s.get("mode") is not None else None,
            )
        )
    return out


def pick_frequency_candidates_mhz(
    spots: list[DxSpot],
    *,
    max_freqs: int,
) -> list[float]:
    seen_hz: set[int] = set()
    out: list[float] = []
    for s in spots:
        hz = int(round(float(s.frequency_mhz) * 1_000_000.0))
        if hz in seen_hz:
            continue
        seen_hz.add(hz)
        out.append(float(hz) / 1_000_000.0)
        if len(out) >= int(max_freqs):
            break
    return out


async def fetch_dxsummit_spots(
    *,
    dx_call: str | None,
    band: str | None,
    modes: str,
    limit: int,
    timeout_seconds: float,
    user_agent: str,
) -> list[DxSpot]:
    urls = [
        "http://www.dxsummit.fi/api/v1/spots",
        "https://www.dxsummit.fi/api/v1/spots",
    ]
    params: dict[str, str] = {
        "limit": str(int(limit)),
        "limit_time": "true",
        "refresh": str(int(time.time() * 1000.0)),
    }
    dx_call_text = str(dx_call).strip() if dx_call is not None else ""
    if dx_call_text:
        params["dx_calls"] = dx_call_text
    band_text = str(band).strip() if band is not None else ""
    if band_text:
        params["include"] = band_text
    modes_text = str(modes).strip()
    if modes_text:
        params["include_modes"] = modes_text

    timeout = aiohttp.ClientTimeout(total=float(timeout_seconds))
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json,text/plain,*/*",
    }
    text: str | None = None
    last_error: BaseException | None = None
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for url in urls:
            try:
                async with session.get(url, params=params) as resp:
                    if int(resp.status) != 200:
                        raise DxSummitError(
                            f"dxsummit 返回状态码: {resp.status} (url={url})"
                        )
                    text = await resp.text(errors="replace")
                    break
            except DxSummitError:
                raise
            except Exception as e:
                last_error = e
                continue
    if text is None:
        detail = (
            f"{type(last_error).__name__}: {last_error}"
            if last_error is not None
            else "unknown error"
        )
        raise DxSummitError(f"dxsummit 请求失败（已尝试 http/https）：{detail}")

    try:
        payload = json.loads(text)
    except Exception as e:
        raise DxSummitError(f"dxsummit 返回不是 JSON: {e}") from e

    raw = spots_from_payload(payload, dx_call=dx_call)
    return normalize_spots(raw, max_count=int(limit))
