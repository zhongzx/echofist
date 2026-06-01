from __future__ import annotations

import base64
import gzip
import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CallsignEntity:
    name: str
    valid_itu: bool


_RSGB_PREFIX_TEXT_B64_GZ = """
H4sIANl/HWoC/51a23biyJJ9z6+Ip1lVa7Wqbe48CiEQV1FIXMRbGrJAhZB8dLEL
P/U/nHmZ3+svmR0pwLi6umfWWd0uKy+KzIyM2LEjZLNCnSTPXmUshVklP4n3eKiR
V0Q5+nJFyTdyTzIWZp06hyLnpwYt4jBXOzJT+UT2KUwxMRNmk77KXKbCbNE4fFJp
KMkeC7NNHXlIZYg3TcPs08IzaSVM59EwnQfdmslt+C3c0iCLZLzLaISxkfMgzIFh
jq7zx2RGMjtKGkHmxDBd8p4hlMJ4GxW7MN5T8qLSTMmMfJWmYZ6kocoIAm9ybZMa
1KK2MGeGOceyxzDTJ/JpEO+w3eVCmGsyiyxPZYT23cvCDAxzgyPvVZyHsaTxQnRc
+lqoU3KmicyzgjpL0fHI28r0KUmTYn+guVLfRGdJvgyhYzy1ZzSDurDJwRduYvoz
2tEZkreH8FlFcp9Qe/IgOgFZB16oY1KnS50+dXzqbIRVoaks0kJYVTLjXZKmUlg1
ss7PaZFRvSOsOvXl6SlEd4NVL08yE1brN7LaNEneeOhfhRKWzfIjfnggW2a5SnlP
3PJkTD0VhT+0Arhlnp7SJAsTaEPPGBZ6ShpjgnrTvT3DGpEFo9lBj7awxmRNyCqe
JFmusKZYOk2220RYru4V1gymF4UvvE//0fpqWH6FakaLHmiWpHmxlxEGqsQjHn75
2L3cKRibXm5B5luSwuysNVlLsla0SIt9Ic/CguI29zsJ2uTluO0i0m8GfMCnSPFp
uxXqshr3SSRFF1qUz4qWKt0p0W2QlZyw6Ux0mzTCWpI+zdVz8RTBVJNvn8kZi+6Y
uqbR7VK3Z3QdaGSnYDl0nSa6Q+qOqDtjN+qrFI50Fl3vb6UtqLs0uhua4WLC5+cw
xvnQ+XcmYlfIP8iQ7ZMcT9hVsmH3EC3sGs4bqQyWqoRdx0mS480NPk3VK22U5NZn
YTdxD1kcSsNR6ZvaJy9sdJ9e2Y/aGG7QNCzUzy+ZZHcMG35apyZuTLsiehvobqCf
DS9SMtVOjf4W+lvob+l7Sc9lbxu9bfS2yVKAFm1tE9hdhMuwB4Y9pDsN0SBVvLiw
R1DESWHHwh5fkUbYE7KnZLu0ODLWKFrMhT3DS3A7ew7ri3bJC6Z5ZGd5ol/2yc4P
YfLMzwuyl2SvqIM14EfCXtPonO4P5zeNEHYAF/4eXvDC3pBfpEfeg273qIdltkr0
+tQvYKRRUjyj5cBiz0me43HIJtiRaX5QkTqd6VMvVfH2wL0T9IbxZ+p5ojciVrMF
3e30HnujP//4b+N3C66q2EO/hSpiSBK9yeU97cs99wpaesyli/RZEp1hQyzI5fmY
mzH08JwW/IaNTKVQB/tCb6bdJAR4qvIqWHaU4HxzXEQRh5d5c+wJ//9uk12kyTP8
8QvdOofv41BGBBBOMg0b7zNK9NgpmvKN3Pp98tPkhOsvV/HoZxWJnh+vyEqTN5Vr
iX6MW1LpHrtU8aUHEH1iTe3kifelAezq/JC6opWMorCMC70iL2INJ73gulq/CDkY
Yu9rsuO9trh+5xrxRogzu+REGO5Sf0D9IfUn1F9QfyW4x2cn00FzArvgCVOckm89
jW8GzC85NORgdRb8OseMJC/HIGqGTWA+RvUuu+pZAWXjLcKZ6K+ob/EZ8OxU7lDf
qeKQMbCenJlwEMGTCOilteLUHhAST0leIPawe8NSHYTz5BkB/SDL8E8bT8BtnSbc
HQFMAkopmAp4LNzzTrJJTgGSkJ6F0yHvNczfVKp37nQe4Ixqe8hVjAvAdTnWb06X
7C08IknRaqHZQmyK5DMQTJuhY9/LIAfn6LHV6mvDav3rauSYwnHIkWEeCmdA3eQE
29/Cjm5Y64zIGQLpcG4Ofs7oAZcQAS4TvnluOsMytiFsphdqoBWilYs3xr8CZuHM
yHEvKhDOnJyv5CTxrkgRVh3vhsDC8X9SHTAlwnrRC5+fAuh3SUuZ611bYQ4NbjAM
7qKJFDYwoIFpDBwajGgwpsGUBgCwXEZnMZjTALa1NAZrMfAeaDDhk6SgPXhtiCD2
PXxKCqhmWKU+DBmhTwxr/Ki2irylGNbZsmMljU6YZbIQwwb7xbjggw+bN32KYYv7
l2wkca5VBOO9yNTxaGjS0DaGHg1xjbEYdqk5BFRAOyH4YxpmhxB6KrvdvczkqyxD
9tCn4YKGS2Axx1ted0Xei4yecBAxXENgzICpIDSgYQIXjsWIRqYx2mgSyJtZeLcw
tqKR1fjxg0b9Gv+LWPRAoxkikkA//cB/99ED4RCnxlw9ApSOmeCeEoDyGd2Na/dJ
QBI6j5oO6TWd5FUbJKxoBJ/7RDz983VyFVs9xNkFREdwvUm4e5Uc4rhZ55VPZ1aB
bgL9ZPoSMv/DnuvcNdKwctK2DLo4ghs2YemvMgQUseZGThNzilSVMlqAOMQ8NiMP
J5DoagMSjpfhhxJxGDQ1lI2uzFlAO+COLxIGoKfOKqzPZZjuw3KdWZVAHAoOCTQP
QdZGszrwJ4NXK+1F44oxbn8kwWOTxh0aWzTu03jAa+PwYjyk8VSMFzR2jbFP4yWN
V+/vifEapvdDnWC06V6MAyBHfsCdwCjGG+oU0Z43LxDkbihMfTHp0uQDwgKFxWRA
k7+CLMBZTGCXV5wFUosJxL1DLYBbTBY0+Qe0BbCLyYomF8BlkMdKpjHt03RgTK+p
yXRiTF2afjWmGzGFGU51WnPLasKfsprpfSYzhcFOoWTMt3Dkpyelr/zyBgZxA8I1
ye2Qa9FMgfe7XRqrJxkjMLt2GfehKtcht0dun9wB9cJYI5KLjbg9/PQfeEmdzAh3
qDsnhFFNIo6Iptrw3BG5YO1vuO13VHUn5EWI08e7rim5ruH6TJb2YXES7lojzWVR
hFKZJkqvtSB3A5XGJywjYG4z+QxwZI5TopGAxb3HsFkNJsK5ARRyQeKuOuHUyTOr
HxvQgDwz6c8//k0zGJviSy/zs9nwkWaAwhq17/sB9jkIpeIJ8MUh+xYgLoyZVYBW
qPg3TgfklSnY0CcwGhRwFtBsZszW1EnlWxih/dC75jxJSV/SJD7Ie1rOky7M7ASs
f2Mvny0efO6fk5knEe1AwObJFv+yQB7wNENRnIDd0xVMOvIuHpgYhfEOvJJdcIag
UaSMt0rMH00+n0y3HFXQLJnoGyApU99ozPcxf+QNRefvtDxnyPWP4XcWA0pn0nxE
8ynNF8Z8U3I5tr55kYEx0sL86xwTA1jpfUpbzCuYhJ8Rfqb4CSo0Qu4cA9FSucuO
mFQRXgWIym68U9lBeMizwuyoQuYcXl3bl6bzXoMvZi+fcffUXgqv+QHCPXUGDum7
9FrQiYxvQpDhyQTh56QuUR3xC1ciECpXmjgzVB4QiIQHe3YMbwzegWQtFh5Y79Tw
5hfWITz/w5oc/LyCI5GHcL4/P+fCW5K3NrzNJbqizezVRFgrYFRmfkDG6C2Bm8lO
AaOBnuwK3hJZTopLxhMjdGzEUGUSyygjoO8lUoMnJGWD0zXipSAJ7wokx36BYFkI
v1oeClEDgAEh6HlEBhVr/n/XWdFp/X1Pla8Bxi782i019yE/OXG5Q/gNMr/tD7JM
aygwhd/UhIlDSZwIpOC/ShXj5JXs5mfhmzotAqn1uxwdcwWxkvy+8G3wMsjkoIKO
gfB7NNiWbNjvv88V/uBuIlrQWbJNdLHEB7eDzacJcM8foT/N9Jzx7ejmt/QjI/Qn
l8Ts/1MkAvDDbZHT5Rn1hD/FCqApwnf/Uxl9QtaHPA15FRIozmcC4c8gtoBtRmxc
pcsZHnaf6UjIC8/BkJ/4jD6SPgn9LPBKrmj35x//M3hJwlQJf/2f7mlEnByuhB8A
vOGjwt8wOIRiYdKC+B+bHolZQONnQMCUym3OByfHSPs20gIL+wgTYoFA2aLFkBaj
poGZE1q8PalLLr2Y0mLK1G0xo8VXiH2Tx0M5MkdUNBaba0YvlhUN5kyv+WDIpp/g
mWJZ5UAUvmFC7VKBYcfSiMHWn+elIqYKtEvAnaagqky3lw1QtS0wXGfIyyabeXZA
esj+umwB94sY+NLlgkAG6zwJ+PAS7EAXQRh3ljYtTWPZv1Sb0H4oH5m4/Q6+4eV6
LxA3ouXgvbKIdtu62PZIcc6714uO2mMag/ky59Roj54J10SQsl6qiejRdOdbEh0v
M5DUhjqpLUUgsT+Ah+enssq45MxHgWNfGxO5/VcBjy4XcB9p6VaJ6zgcOF+/wT53
+oBLG6MVjNZ02RTpnXxKdS7DI7OKzYWzQldr0Jowr88zWJ/Mub2E/pCsYdvvBHOJ
wM4QUV6IJcNtmQYuZw2ahflWhullXus+rnGzJ6PjlcJw20O6g2xdJZBdzjA3jziF
3cU+L6NueoyVrjUt4s2Pu9eAabvXEDTnIsyyATTrB/3yZcZB5dflHFAoZ1wH2YWU
v47TFuf+IjZ4vzZ6hDygpEpP2jS/ttmJL8nuErHSe1bIuIBVO8632Bry8EXhZvcX
k0VquQf5ifdiuSir0vwwlkdY5u5VqWduIoGVJ00US8uGHpFE6TXWtAzuip/L4JGC
4gjZV1w4l92VMkgqspGsaNvgfliSaaz6tBoYK01vxWpirFxafTVWG7ECg119JLc/
l+xX9+R2Bf66+r/I7dqmdcdYO7DyH5xyrHs1qOOFzYr64V7tdPVoPTTW7t251l9p
PS8L2B9K/FzV5su0H8QaBBW2xiGqJzMIXnAAeUpYpWtk4qHKQaKouhLrFRSc3Hgm
OGeyTUsEu4aS9bqsxuOB69BbCXkBrYGeZ8nsVqw3dTTbADCkytrvFdoiMD/Qibvw
KoJOYFFgG4HD93xBoWDAJct/iWAI+hgjLhYiGJF3ZoofABtkzgXzYHKJtL4pgul7
2UEELgUzIwBxQ0hnShV490UIESwo8EGkUuAffVI/YBswzkhC6GcRLClYGUHAGKfe
CoRndAHNX5TGkWBzN5uChdhUaBOenuTTqxKb6i3r3F5ql5sG7DhLXhKxufmdZlIb
kFYk/XpOhzaI/yFwJeJPRxsLQQKTEcxUuI+B8RkWh/WWSYJhHtMkB58pI9tBHRWD
6abbZKh3uAzILWBBtlVxdilYbrptZtCa08B6rIJJu84A9TcantGDaZxP79YpNqPH
y54vpXPdc8sy3zuhg1Fbl8jR4C9o2JIs9NiY7mrmaDYZC/IDFyZ5tMW1yxMo8bZs
I68utheM+3IByNPzk4p05XIzuZf2weaxEAtniZAiNjN4pzaHs9h4tJnTZvGRR+tz
lWwJM1p/RQJd/YXHXvS3NDabSxb0YWHOkIIH8Wg+3F3ZJIzCnCt2bopQXCbquFv6
BJNUv5X1rM/iUZe0t4f4LHlvXzCsyUJ8F8ExC+RcPQHi5ZXSyzyhT1cZf//xrNL9
uUyAaPVeSKgMflkwqAzvqgUIaPelgsrin+sEldV7kaDKyUAsAWbVDij1Hv17XQKr
dpqMhHv4YsYP8jt+f+IvAyknlfFnwguY1cKuC46eBb/ThjfvUvAe/tL2RVQtshG/
meIhkFzy6KoFR43j5Km8smq38uHKe+H3UHeC1HJtSjMJPSnJi5MsX8E12tmr5I8K
2NQrX7f+2FO1jWrvrgZc7f8z8FaXQCeAHDyzuqJ3qBXV9YdNXbcOLpoUL1zT/8KN
MhMeXCSL6uauIFwzjZp1iRQfluco0quJWteoDe4/n1F3IWpDBGYy34B6MvwOAKqN
b8ShNnlHuw8CGQyXD6I2faQG2OlH5Ku5muzgxX2aiBrsEJCEbPsIgb6u0pBritri
+tlgWrJAuMQesPemWxh+HIDc1xYx//ppZh+yXyTP8SwXDNnGr9/Yr0POTtAN3ow3
mT1/fJFBIkjSI89ZDqyfh3EVMQKia/P4qkOrJI2YSsdHmG+GCLfnQmb3i/WFVqK2
LAvu5DiitiqzST88IY7U1lTbQFepVJGom/wV7ixFvXPBaVG3rt97yZqKukO+jN80
4teHVB/dqvQfVM4F/NGDqI/v/3ygzuFtrz/x1WfXUhK5G1Gf8/dguZcZgp+o+xeX
KRdZlC+JOkwxQRZXX93VAbhkWl/TAncBjlYPqL4BFAOJRMMqQy0FI9HoGo3hr03N
YFNrjKgx/mDPZcnKGYuGe02pya+Lxuz2lwZkzkTDp8bib2oMjRU1kPKzXclINAIa
wuUYpZtDozktK+40NEXT/SAgUEjvRHNGY5Ul+SERza8MuvI1FE3vUuggbyKaa2qu
EHtLdTY/fn0gZyNaJrU61EIWN3jnJBR0RGv4vnjLvf3NCJkV0ZrpTIwhTbT0ujsw
WjwjkS3OXIBu3e+hbfIXPFijFG1E/gNPaDtljBDtIbUHtCn/eqHNNe9X2J9AUuTx
Z0mJA2JPoj2p6PMhdnzSvzOmL+1JQ1fyDnedCAYtDLT4Y4l8lceP8x9I/wUG4siv
P7ILzrSQPkei/ZXa818RQ1Z/WShoL5huIncKRXv5XscSyM6ua9Kn93y93Ol/XTfG
O60Q9gqIfNV22Q6ovdGVv3Any4Dvg+Vjpf8FIGQ2bLUjAAA=
""".strip()


_PREFIX_CORE_RE = re.compile(r"^[A-Z0-9]{1,8}$")
_PREFIX_TOKEN_RE = re.compile(
    r"^(?:"
    r"(?:[A-Z]{1,2}\d{0,2}[A-Z]{0,2})"
    r"|"
    r"(?:\d[A-Z]{0,2}\d?[A-Z]{0,2})"
    r"|"
    r"(?:[A-Z]{1,3}\d{1,2}[A-Z]{0,3})"
    r")$"
)
_DIGIT_OR_RANGE_RE = re.compile(r"^\d(?:-\d)?$")


_ENTITY_ALIASES: dict[str, str] = {
    "USA": "United States of America",
    "UK": "United Kingdom",
    "UAE": "United Arab Emirates",
}


def _decode_rsgb_prefix_text() -> str:
    raw = base64.b64decode(_RSGB_PREFIX_TEXT_B64_GZ.encode("ascii"))
    return gzip.decompress(raw).decode("utf-8", errors="replace")


def _normalize_token_chars(token: str) -> str:
    return (
        token.replace("–", "-")
        .replace("—", "-")
        .replace("−", "-")
        .replace("‑", "-")
        .strip()
    )


def _normalize_prefix_token(token: str) -> str:
    s = _normalize_token_chars(token)
    s = s.strip("()[]{}.,;:")
    if s.startswith("/"):
        s = s[1:]
    if "/" in s:
        s = s.split("/", maxsplit=1)[0]
    s = re.sub(r"[^A-Z0-9-]+", "", s.upper())
    if s.startswith("FTN") and len(s) == 4:
        s = "FT5" + s[-1]
    if s.startswith("4UN"):
        s = "4U1" + s[3:]
    return s


def _is_prefix_token(token: str) -> bool:
    if any(ch.islower() for ch in token):
        upper = token.upper()
        if not (upper.startswith("FTN") or upper.startswith("4UN")):
            return False
    s = _normalize_prefix_token(token)
    if not s:
        return False
    if "-" in s:
        a, b = s.split("-", maxsplit=1)
        return bool(_PREFIX_TOKEN_RE.match(a)) and bool(_PREFIX_TOKEN_RE.match(b))
    if _PREFIX_TOKEN_RE.match(s) is not None:
        if len(s) <= 2:
            return True
        if any(ch.isdigit() for ch in s):
            return True
        if s[0].isdigit():
            return True
    return False


def _canonicalize_entity_name(entity_text: str) -> str:
    text = " ".join(entity_text.strip().split())
    text = text.strip("()[]{}.,;:")
    if not text:
        return ""
    if text.startswith("USA"):
        return "United States of America"
    if text == "Republic Fiji":
        return "Republic of Fiji"
    return _ENTITY_ALIASES.get(text, text)


def _expand_simple_range(range_token: str) -> list[str]:
    s = _normalize_prefix_token(range_token)
    if "-" not in s:
        return [s]
    a, b = s.split("-", maxsplit=1)
    if len(a) != len(b) or not a or not b:
        return [a, b]
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if i != len(a) - 1:
        return [a, b]
    start = a[-1]
    end = b[-1]
    base = a[:-1]
    if start.isdigit() and end.isdigit():
        s0 = int(start)
        s1 = int(end)
        lo = min(s0, s1)
        hi = max(s0, s1)
        return [base + str(d) for d in range(lo, hi + 1)]
    if start.isalpha() and end.isalpha():
        o0 = ord(start)
        o1 = ord(end)
        lo = min(o0, o1)
        hi = max(o0, o1)
        return [base + chr(o) for o in range(lo, hi + 1)]
    return [a, b]


def _extract_prefixes_and_entity(line: str) -> tuple[list[str], str]:
    tokens = [_normalize_token_chars(t) for t in line.split() if t.strip()]
    entity_start = 0
    while entity_start < len(tokens) and _is_prefix_token(tokens[entity_start]):
        entity_start += 1

    prefix_tokens = tokens[:entity_start]
    entity_tokens = tokens[entity_start:]

    alias_tokens: list[str] = []
    kept_entity_tokens: list[str] = []
    for t in entity_tokens:
        if _is_prefix_token(t):
            alias_tokens.append(t)
        else:
            kept_entity_tokens.append(t)

    all_prefix_tokens = prefix_tokens + alias_tokens
    entity_text = " ".join(kept_entity_tokens).strip()
    entity_text = _canonicalize_entity_name(entity_text)
    return all_prefix_tokens, entity_text


def _build_prefix_map() -> tuple[dict[str, CallsignEntity], int]:
    prefix_to_entity: dict[str, CallsignEntity] = {}
    max_len = 0
    text = _decode_rsgb_prefix_text()
    carry_alpha: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        prefix_tokens, entity_text = _extract_prefixes_and_entity(line)
        if not entity_text:
            continue

        expanded_tokens: list[str] = []
        for token in prefix_tokens:
            nt = _normalize_prefix_token(token)
            if not nt:
                continue
            if _DIGIT_OR_RANGE_RE.match(nt) is not None and carry_alpha is not None:
                nt = carry_alpha + nt
            if "-" in nt:
                expanded_tokens.extend(_expand_simple_range(nt))
            else:
                expanded_tokens.append(nt)

            if nt and any(ch.isalpha() for ch in nt):
                alpha = "".join(ch for ch in nt if ch.isalpha())
                if alpha:
                    carry_alpha = alpha

        for prefix in expanded_tokens:
            core = prefix.strip().upper()
            if not core or _PREFIX_CORE_RE.match(core) is None:
                continue
            valid_itu = not (core.startswith("1") or core.startswith("Q"))
            if core not in prefix_to_entity:
                prefix_to_entity[core] = CallsignEntity(
                    name=entity_text,
                    valid_itu=valid_itu,
                )
                max_len = max(max_len, len(core))

    return prefix_to_entity, max_len


_PREFIX_TO_ENTITY, _MAX_PREFIX_LEN = _build_prefix_map()


def normalize_callsign_token(token: str) -> str:
    return re.sub(r"[^A-Z0-9/]+", "", token.strip().upper())


def detect_dxcc_entity(callsign: str, *, allow_non_itu: bool = False) -> str | None:
    normalized = normalize_callsign_token(callsign)
    if not normalized:
        return None
    head = normalized.split("/", maxsplit=1)[0]
    upper = head.upper()
    for i in range(min(_MAX_PREFIX_LEN, len(upper)), 0, -1):
        prefix = upper[:i]
        entity = _PREFIX_TO_ENTITY.get(prefix)
        if entity is None:
            continue
        if entity.valid_itu or allow_non_itu:
            return entity.name
    return None
