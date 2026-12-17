"""Place-name helpers shared by ingest.py and engine.py (standard library only).

The old database and the manager's spreadsheets name the same school differently
("Skibbereen Community School, Gortnaclohy, ..." vs "SCS"), so every name goes through
`place_key`, which normalises it and maps known aliases to one canonical key.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# (regex on the normalised name, canonical key, display name)
SCHOOL_ALIASES: list[tuple[str, str, str]] = [
    (r"^(scs|skibbereen community school|gortnaclohy)\b", "skibbereen community school", "Skibbereen Community School"),
    (r"^(mtsm|mount saint michael|mount st michael)", "mount saint michaels secondary school", "Mount Saint Michael's Secondary School"),
    (r"^sacred heart", "sacred heart secondary school clonakilty", "Sacred Heart Secondary School Clonakilty"),
    (r"^scoil na mbuachaill", "scoil na mbuachaill", "Scoil na mBuachaillí"),
    (r"^st patricks", "st patricks boys national school skibbereen", "St Patrick's Boys' National School Skibbereen"),
    (r"^st jos(e|he)phs", "st josephs convent of mercy national school", "St Joseph's Convent of Mercy National School"),
    (r"^ardfield", "ardfield national school", "Ardfield National School"),
    (r"^rath (ns|national)", "rath national school", "Rath National School"),
    (r"^glandore", "glandore national school", "Glandore National School"),
    (r"^union hall", "union hall national school", "Union Hall National School"),
    (r"^castletownshend", "castletownshend mixed national school", "Castletownshend Mixed National School"),
    (r"^lisavar?id", "lisavaird mixed national school", "Lisavaird Mixed National School"),
    (r"^abbeystrewry", "abbeystrewry national school", "Abbeystrewry National School"),
    (r"^rathbarry", "rathbarry national school", "Rathbarry National School"),
    (r"^drinagh", "drinagh national school", "Drinagh National School"),
    (r"^drimoleague", "drimoleague national school", "Drimoleague National School"),
    (r"^caheragh", "caheragh national school", "Caheragh National School"),
    (r"^castledonovan", "castledonovan national school", "Castledonovan National School"),
    (r"^reenascreena", "reenascreena national catholic school", "Reenascreena National Catholic School"),
    (r"^leap (ns|national)", "leap national school", "Leap National School"),
    (r"^gaelscoil", "gaelscoil skibbereen", "Gaelscoil Skibbereen"),
]

# Destinations that appear under several spellings.
PLACE_ALIASES: list[tuple[str, str]] = [
    (r"^(aghamilla|ahamilla|clonakilty gaa)", "clonakilty gaa club"),
    (r"^(drinagh (astro|soccer|rfc|rangers))", "drinagh rangers fc"),
    (r"^(pairc ui chaoimh|pairc ui caoimh|pairc uí chaoimh)", "pairc ui chaoimh"),
    (r"^(mtu|munster technological)", "mtu bishopstown campus students parking"),
    (r"^(ul|university of limerick)\b", "university of limerick"),
    (r"^dunmanway swimming", "dunmanway swimming pool cork county council"),
    (r"^schull (cc|community)", "schull community college"),
]


def normalise(text: str) -> str:
    """Lower-case ASCII words only: accents folded, punctuation and stray bytes dropped."""
    t = unicodedata.normalize("NFKD", str(text))
    t = t.encode("ascii", "ignore").decode("ascii").lower()
    t = t.replace("'", "")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def place_key(text: str) -> str:
    """Canonical key for a school or destination: first comma-separated part, normalised."""
    first = str(text).split(",")[0]
    key = normalise(first)
    for pattern, canonical, _ in SCHOOL_ALIASES:
        if re.search(pattern, key):
            return canonical
    for pattern, canonical in PLACE_ALIASES:
        if re.search(pattern, key):
            return canonical
    return key


def school_display(text: str) -> str:
    """Nice name for a school if it is a known one, otherwise the text as given."""
    key = normalise(str(text).split(",")[0])
    for pattern, _, display in SCHOOL_ALIASES:
        if re.search(pattern, key):
            return display
    return str(text).strip()


def same_place(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) >= 6 and (a in b or b in a):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85
