from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CallsignPrefixRule:
    pattern: re.Pattern[str]
    dxcc_entity: str


_RULES: tuple[CallsignPrefixRule, ...] = (
    CallsignPrefixRule(
        pattern=re.compile(r"^(?:BY|BA|BD|BG|BT|BZ)", re.IGNORECASE),
        dxcc_entity="China",
    ),
    CallsignPrefixRule(
        pattern=re.compile(
            r"^(?:JA|JB|JC|JD|JE|JF|JG|JH|JI|JJ|JK|JL|JM|JN|JO|JP|JQ|JR|JS)",
            re.IGNORECASE,
        ),
        dxcc_entity="Japan",
    ),
    CallsignPrefixRule(
        pattern=re.compile(r"^(?:VK|AX)", re.IGNORECASE),
        dxcc_entity="Australia",
    ),
    CallsignPrefixRule(
        pattern=re.compile(r"^(?:3D2)", re.IGNORECASE),
        dxcc_entity="Fiji",
    ),
)


def normalize_callsign_token(token: str) -> str:
    return re.sub(r"[^A-Z0-9/]+", "", token.strip().upper())


def detect_dxcc_entity(callsign: str) -> str | None:
    normalized = normalize_callsign_token(callsign)
    if not normalized:
        return None
    head = normalized.split("/", maxsplit=1)[0]
    for rule in _RULES:
        if rule.pattern.match(head) is not None:
            return rule.dxcc_entity
    return None
