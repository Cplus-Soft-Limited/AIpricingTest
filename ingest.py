"""Turn the manager's enquiry spreadsheets into a clean trips table (standard library only).

    python ingest.py

Reads  data/enquiries_archive_2026.csv and data/enquiries_current.csv
Writes data/enquiries_clean.csv, which engine.py merges with the old quotation export.

Privacy: only the school, date, passengers, details, price and status columns are read.
Names, phone numbers and emails are never touched, and the free-text details are not
copied to the output. Only the destination phrase is extracted from them.

The sheets are free text, so this is a best-effort parser. Anything it cannot read with
confidence is skipped and counted in the summary it prints, never guessed.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from places import place_key, same_place, school_display

DATA = Path(__file__).parent / "data"
SOURCES = [
    (DATA / "enquiries_archive_2026.csv", "enquiry_archive"),
    (DATA / "enquiries_current.csv", "enquiry_current"),
]
OLD_EXPORT = DATA / "Total_quotations_lead.csv"
OUT = DATA / "enquiries_clean.csv"
ID_BASE = 900_000  # keeps ids clear of the old export's ids

OUT_COLS = [
    "id", "pickup_location", "dropoff_location", "is_roundtrip", "number_of_passengers",
    "travel_date", "status", "admin_price", "total_distance",
    "source", "price_unit", "seats", "buses", "wheelchair", "status_inferred", "enquiry_no", "distance_source",
]

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def decode_mixed(raw: bytes) -> str:
    """The sheets mix encodings: the euro sign is UTF-8 but accented letters are Windows-1252."""
    parts, pos = [], 0
    for m in re.finditer(rb"[\xc2-\xf4][\x80-\xbf]+", raw):
        parts.append(raw[pos:m.start()].decode("cp1252", "replace"))
        try:
            parts.append(m.group(0).decode("utf-8"))
        except UnicodeDecodeError:
            parts.append(m.group(0).decode("cp1252", "replace"))
        pos = m.end()
    parts.append(raw[pos:].decode("cp1252", "replace"))
    return "".join(parts)


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ").replace("\u200b", "")).strip()


# ------------------------------------------------------------------- dates
def parse_enquiry_date(s: str) -> date | None:
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", s or "")
    if not m:
        return None
    d, mo, y = int(m[1]), int(m[2]), int(m[3])
    y += 2000 if y < 100 else 0
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_needed(s: str, enquiry_date: date | None) -> date | None:
    """First date in a 'DATE NEEDED' cell, e.g. 'Thu, 15 Jan 26' or '8th Jan'."""
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*\.?,?[ \t]*(?:'?(\d{2,4})(?![\d]|\s*(?:st|nd|rd|th)\b))?", s or "")
    if not m or m[2].lower() not in MONTHS:
        return None
    day, mon = int(m[1]), MONTHS[m[2].lower()]
    year = None
    if m[3]:
        year = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
        if not 2024 <= year <= 2030:
            year = None
    had_year = year is not None
    if year is None and enquiry_date:
        year = enquiry_date.year
    if year is None:
        return None
    try:
        d = date(year, mon, day)
    except ValueError:
        return None
    if not had_year and enquiry_date and (enquiry_date - d).days > 60:
        d = date(year + 1, mon, day)
    return d


# ---------------------------------------------------------------- passengers
def parse_pax(s: str) -> tuple[int | None, int | None, int]:
    """Return (passengers, seats, buses) from the passengers cell."""
    t = clean(s).lower()
    seats, buses = None, 1
    m = re.search(r"(\d)\s*x\s*(\d{2,3})\s*seat", t)
    if m:
        buses, seats = int(m[1]), int(m[2])
        return None, seats, buses
    m = re.search(r"(\d{2,3})\s*seat", t)
    if m:
        return None, int(m[1]), 1
    m = re.search(r"(\d+)\s*(?:kids|pupils|children|students|pax)?\s*(?:&|and|plus|\+)?\s*(\d+)\s*(?:adults?|staff|teachers?|adu)", t)
    if m:
        return int(m[1]) + int(m[2]), None, 1
    m = re.match(r"\s*(\d+)\s*\+\s*(\d+)\s*$", t)
    if m:
        return int(m[1]) + int(m[2]), None, 1
    m = re.search(r"(\d+)\s*-\s*(\d+)", t)
    if m:
        return max(int(m[1]), int(m[2])), None, 1
    m = re.search(r"\d+", t)
    if m and 1 <= int(m[0]) <= 300:
        return int(m[0]), None, 1
    return None, None, 1


# -------------------------------------------------------------------- price
def parse_price(text: str) -> list[dict]:
    """Return price options found in a price cell: {price, seats, buses, unit, pax}.

    kind 'free' (price 0) is returned for free trips; anything unreadable gives [].
    """
    t = clean(text)
    t = re.sub(r"(?i)trip\s*id\s*:?\s*#?\s*\d+(\s*(?:&|and)\s*\d+)?", " ", t)
    t = re.sub(r"#\d+", " ", t)
    t = re.sub(r"(?i)\bref\.?\s+(?!\d)[a-z]+", " ", t)
    t = clean(t)
    low = t.lower()
    if "extra" in low:  # e.g. "€100 extra = €450": the add-on is not a trip price, the total is
        if "=" not in t:
            return []
        t = t.split("=", 1)[1]
        low = t.lower()
    if re.search(r"free of charge|no charge|not interested", low):
        return [{"price": 0, "seats": None, "buses": 1, "unit": "free", "pax": None}]
    if re.search(r"(?:each|per seat|per head)\b(?!\s*day)", low) and not re.search(r"per week", low):
        return []  # per-seat / per-head pricing is not a trip price
    unit = "week" if re.search(r"per week|weekly|/\s*week|a week", low) else "trip"
    global_buses = 1
    m = re.search(r"(\d)\s*buses", low)
    if m:
        global_buses = int(m[1])

    # "23 pax 250/39 pax 300" style options
    pax_opts = re.findall(r"(\d{1,3})\s*pax\s*(\d{2,4})\b", low)
    if len(pax_opts) >= 2:
        return [{"price": int(p), "seats": None, "buses": 1, "unit": unit, "pax": int(n)} for n, p in pax_opts
                if 15 <= int(p) <= 6000]

    opts: list[dict] = []
    amounts = list(re.finditer(r"€\s*(\d[\d,]*(?:\.\d+)?)", t))
    if not amounts:
        m = re.match(r"^\W*(?:[A-Za-z]\s+)?(\d{2,4})(?:\.\d+)?\b(?!\s*(?:pax|seat|passenger))", t)
        if m:
            amounts = [m]
    for m in amounts:
        price = int(round(float(m[1].replace(",", ""))))
        if not 15 <= price <= 6000:
            continue
        before = low[max(0, m.start() - 22):m.start()]
        after = low[m.end():m.end() + 34]
        seats, buses = None, global_buses
        mb = re.search(r"(\d)\s*x\s*(\d{2,3})\s*seat\w*\W*$", before) or re.match(r"^\W*(?:for\s+)?(\d)\s*x\s*(\d{2,3})", after)
        if mb:
            buses, seats = int(mb[1]), int(mb[2])
        else:
            ms = (re.search(r"(\d{2,3})\s*[- ]?\s*seat\w*\W*$", before)
                  or re.match(r"^\W*(?:per week\s*)?(?:both ways\s*)?(?:for|per)?\s*(?:an?\s+)?(\d{2,3})\s*[- ]?\s*seat", after))
            if ms:
                seats = int(ms[1])
            elif re.search(r"decker\W*$", before) or re.match(r"^\W*(?:for\s+)?(?:an?\s+)?(?:\d{2,3}\s*seater\s+)?double[- ]decker", after):
                seats = 86
        if seats is not None and not 6 <= seats <= 90:
            seats = None
        opts.append({"price": price, "seats": seats, "buses": buses, "unit": unit, "pax": None})
    return opts


def choose_option(opts: list[dict], pax: int | None) -> int:
    """Which of several quoted vehicle options was most likely the one for this group."""
    if len(opts) == 1:
        return 0
    if pax is None:
        return 0
    sized = [(o["seats"], i) for i, o in enumerate(opts) if o["seats"] and o["buses"] == 1 and o["seats"] >= pax]
    if sized:
        return min(sized)[1]
    return 0


# -------------------------------------------------------------------- route
_STOP = re.compile(
    r"\s+(?:ret(?:urn|urning|un)?\b|teacher|staff\b|ref\b|\(|for\b|\*|then\b|and then|stop(?:ping)?\b|one[- ]way|"
    r"due back|pick\s*up\b|pickup\b|leaving\b|collection\b|to be\b|to arrive|to get|arrive|arrival|drop[- ]?off|"
    r"\d{1,2}[:.]\d{2}|\d{1,2}\s?(?:am|pm)\b|[-–—]\s|on the|where|they\b|students|pupils|will\b|group|date|"
    r"around|approx|half\b|race\b|match\b|game\b|\d+\s+return|at\s+\d)",
    re.I)
_ROUTE = re.compile(r"(?:pick\s*-?\s*up|pickup|leave|leaving|depart(?:ing)?)\b(.*?)\bto\b\s+(.+)", re.I)


def parse_route(details: str) -> str | None:
    """Destination phrase from details like '09:00am Pick up SCS to Muskerry RFC Ret 4pm'."""
    d = clean(details)
    if not d:
        return None
    m = _ROUTE.search(d)
    raw = m[2] if m else None
    if raw is None:
        m2 = re.match(r"^[^,]{2,40}?\bto\b\s+(.+)", d)
        raw = m2[1] if m2 else None
    if not raw:
        return None
    dest = _STOP.split(raw)[0].strip(" ,.;:-–")
    dest = re.sub(r"^(?:go to|get to|be at|be in|arrive at|arrive in)\s+", "", dest, flags=re.I)
    if re.search(r"\s+to\s+", dest, re.I):
        dest = re.split(r"\s+to\s+", dest, flags=re.I)[-1].strip()
    if re.match(r"(?i)return\b|do a\b", dest):
        return None  # a sentence about the return leg, not a place
    return dest[:80] or None


# ------------------------------------------------------------------- status
def map_status(s: str) -> tuple[str | None, bool]:
    """(status, inferred). 'YES ... TRIP ID' means uploaded to the school system: the
    later archive rows carry that instead of Booked, so it is read as booked (inferred)."""
    t = clean(s).lower()
    if not t:
        return None, False
    if t.startswith("not booked"):
        return "REJECTED", False
    if t.startswith("booked"):
        return "BOOKED", False
    if t.startswith(("yes", "updated", "same still")):
        return "BOOKED", True
    if t.startswith(("price given", "no answer", "waiting")):
        return "QUOTED", False
    return None, False


# ------------------------------------------------------------------ parsing
def column_map(header: list[str]) -> dict[str, int | None]:
    h = [clean(c).lower() for c in header]

    def find(name: str) -> int | None:
        return h.index(name) if name in h else None

    return {"enq": find("enquiry number"), "school": find("school"), "needed": find("date needed"),
            "pax": find("no. passengers"), "details": find("details"), "price": find("price"),
            "status": find("status")}


def parse_file(path: Path, source: str, stats: Counter) -> list[dict]:
    rows = list(csv.reader(io.StringIO(decode_mixed(path.read_bytes()), newline="")))
    cols = column_map(rows[0])
    get = lambda r, k: r[cols[k]] if cols[k] is not None and cols[k] < len(r) else ""  # noqa: E731

    out: list[dict] = []
    school = ""
    enq_no = ""
    enq_date: date | None = None
    route: tuple[str, bool] | None = None
    ticket_ctx = False
    last_travel: date | None = None
    last_pax: int | None = None

    for r in rows[1:]:
        if not any(clean(c) for c in r):
            continue
        if clean(get(r, "school")):
            school = clean(get(r, "school"))
            enq_no = clean(get(r, "enq"))
            enq_date = parse_enquiry_date(r[0]) or enq_date
            route, last_travel, last_pax, ticket_ctx = None, None, None, False
        elif clean(r[0]):  # a new enquiry row with no school: do not attribute it to the previous school
            school, route = "", None

        details = clean(get(r, "details"))
        if re.search(r"tickets?\b", details, re.I):
            ticket_ctx = True  # train / bus tickets are priced per ticket, not per trip
        one_way = bool(re.search(r"one[- ]way|drop[- ]?off only", details, re.I))
        dest = parse_route(details)
        if dest:
            route = (dest, not one_way)
        travel = parse_needed(get(r, "needed"), enq_date) or last_travel
        if travel:
            last_travel = travel
        pax, pax_seats, pax_buses = parse_pax(get(r, "pax"))

        opts = parse_price(get(r, "price"))
        if not opts:
            if clean(get(r, "price")) and re.search(r"\d", get(r, "price")) and not re.search(r"(?i)trip\s*id", get(r, "price")):
                stats["skipped: price not understood"] += 1
            continue
        if opts[0]["unit"] == "free":
            stats["skipped: free of charge"] += 1
            continue
        if not school:
            stats["skipped: no school"] += 1
            continue
        if ticket_ctx or re.search(r"tickets?\b", clean(get(r, "price")), re.I):
            stats["skipped: ticket price"] += 1
            continue
        if not travel:
            stats["skipped: no date"] += 1
            continue

        status, inferred = map_status(get(r, "status"))
        own_status = status is not None
        pick = choose_option(opts, pax)
        for i, o in enumerate(opts):
            n = o["pax"] or pax
            if n is None and o["seats"]:
                n = o["seats"]
            if n is None and pax_seats:
                n = pax_seats
            if n is None:
                n = last_pax
            if n is None:
                stats["skipped: no passenger count"] += 1
                continue
            if n:
                last_pax = n
            st = status if (own_status and i == pick) else "QUOTED"
            rt = route[1] if route and not dest else (not one_way)
            out.append({
                "pickup_location": school_display(school),
                "dropoff_location": (route[0] if route else ""),
                "is_roundtrip": rt,
                "number_of_passengers": n,
                "travel_date": travel.isoformat(),
                "status": st,
                "admin_price": o["price"],
                "total_distance": "",
                "source": source,
                "price_unit": o["unit"],
                "seats": o["seats"] or pax_seats or "",
                "buses": o["buses"] if o["buses"] > 1 else pax_buses,
                "wheelchair": bool(re.search(r"wheel ?chair", details + " " + clean(get(r, "pax")), re.I)),
                "status_inferred": bool(inferred and own_status and i == pick),
                "enquiry_no": (re.match(r"\d+", str(enq_no).strip()) or [""])[0],  # number only, no names
                "distance_source": "",
            })
    return out


# ------------------------------------------------------------------- dedupe
RANK = {"BOOKED": 3, "QUOTED": 2, "REJECTED": 1}
GENERIC = {"school", "college", "community", "national", "club", "gaa", "centre", "center", "park",
           "hotel", "county", "cork", "ireland", "ns", "the", "and", "pitch", "grounds", "road"}


def shares_word(a: str, b: str) -> bool:
    """True if two place names share a distinctive word ('schull' in 'Schull CC' / 'Schull Community College')."""
    wa = {w for w in a.split() if len(w) >= 4 and w not in GENERIC}
    wb = {w for w in b.split() if len(w) >= 4 and w not in GENERIC}
    return bool(wa & wb)


def load_old_export() -> list[dict]:
    old = []
    if not OLD_EXPORT.exists():
        return old
    with open(OLD_EXPORT, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                price = float(r["admin_price"])
            except (TypeError, ValueError):
                continue
            try:
                dist = float(r["total_distance"])
            except (TypeError, ValueError):
                dist = None
            old.append({"school": place_key(r["pickup_location"]), "date": (r["travel_date"] or "")[:10],
                        "dest": place_key(r["dropoff_location"]), "price": price, "dist": dist,
                        "rt": str(r["is_roundtrip"]).lower() == "true"})
    return old


def drop_duplicates(trips: list[dict], old: list[dict], stats: Counter) -> list[dict]:
    """Drop repeated sheet rows, then rows the old export already holds.

    A sheet row counts as already known only if the school, date and price (within 2%) all
    match AND the destination matches. A different price for the same trip is kept: it is
    another vehicle option the manager quoted, which the old export does not have.
    """
    best: dict[tuple, dict] = {}
    for t in trips:
        key = (place_key(t["pickup_location"]), t["travel_date"], place_key(t["dropoff_location"]),
               t["admin_price"], t["number_of_passengers"])
        if key in best:
            stats["dropped: repeated row in sheets"] += 1
            if RANK[t["status"]] > RANK[best[key]["status"]]:
                best[key] = t
        else:
            best[key] = t
    trips = list(best.values())

    by_day: dict[tuple[str, str], list[dict]] = {}
    for o in old:
        by_day.setdefault((o["school"], o["date"]), []).append(o)
    kept = []
    for t in trips:
        dk = place_key(t["dropoff_location"])
        hits = by_day.get((place_key(t["pickup_location"]), t["travel_date"]), [])
        if any(abs(o["price"] - t["admin_price"]) <= 0.02 * t["admin_price"]
               and (same_place(o["dest"], dk) or shares_word(o["dest"], dk)) for o in hits):
            stats["dropped: same trip already in old export"] += 1
        else:
            kept.append(t)
    return kept


def borrow_distances(trips: list[dict], old: list[dict], stats: Counter) -> None:
    """Fill total_distance from the old export when it has the same school -> destination trip."""
    known: dict[tuple[str, bool], list[tuple[str, float]]] = {}
    for o in old:
        if o["dist"]:
            known.setdefault((o["school"], o["rt"]), []).append((o["dest"], o["dist"]))
    for t in trips:
        dk = place_key(t["dropoff_location"])
        if not dk:
            continue
        match = sorted(d for k, d in known.get((place_key(t["pickup_location"]), bool(t["is_roundtrip"])), [])
                       if same_place(k, dk))
        if match:
            t["total_distance"] = match[len(match) // 2]
            t["distance_source"] = "old_export"
            stats["distance borrowed from old export"] += 1


def main() -> None:
    stats: Counter = Counter()
    trips: list[dict] = []
    for path, source in SOURCES:
        if not path.exists():
            print(f"missing {path.name}, skipped")
            continue
        parsed = parse_file(path, source, stats)
        print(f"{path.name}: {len(parsed)} priced trip lines")
        trips += parsed
    old = load_old_export()
    trips = drop_duplicates(trips, old, stats)
    borrow_distances(trips, old, stats)
    trips.sort(key=lambda t: (t["travel_date"], t["pickup_location"]))
    for i, t in enumerate(trips):
        t["id"] = ID_BASE + i
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=OUT_COLS)
        w.writeheader()
        w.writerows(trips)

    print(f"\nwrote {len(trips)} trips to {OUT}")
    print("status:", dict(Counter(t["status"] for t in trips)))
    print("with destination:", sum(1 for t in trips if t["dropoff_location"]), "of", len(trips))
    print("per-week prices:", sum(1 for t in trips if t["price_unit"] == "week"))
    for k, v in sorted(stats.items()):
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
