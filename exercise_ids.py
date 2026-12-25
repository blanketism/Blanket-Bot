"""find exercise IDs in free text according to different numbering styles."""

import re

# These stop 1.2 from matching inside 1.2.3.
_START = r"(?<![\d.])"

_END = r"(?!\.?\d)"

_PATTERNS = {
    "1B3": re.compile(
        _START + r"(\d{1,2})\s*\.?\s*([A-Ga-g])\s*[.\-#]?\s*#?\s*(\d{1,3})" + _END
    ),
    "1.2.3": re.compile(
        _START + r"(\d{1,2})\.(\d{1,2})\s*(?:\.|#|-|\s#?)\s*(\d{1,3})" + _END
    ),
    "1.2": re.compile(_START + r"(\d{1,2})\s*(?:\.|#|\s#)\s*(\d{1,3})" + _END),
}

NUMBERINGS = tuple(_PATTERNS)


def _normalize(numbering: str, groups: tuple[str, ...]) -> str:
    if numbering == "1B3":
        ch, sec, n = groups
        return f"{int(ch)}{sec.upper()}{int(n)}"
    return ".".join(str(int(g)) for g in groups)


def find_ids(numbering: str, text: str) -> list[str]:
    found: list[str] = []
    for m in _PATTERNS[numbering].finditer(text):
        ex = _normalize(numbering, m.groups())
        if ex not in found:
            found.append(ex)
    return found


def single_id(numbering: str, text: str) -> str | None:
    ids = find_ids(numbering, text)
    return ids[0] if len(ids) == 1 else None
