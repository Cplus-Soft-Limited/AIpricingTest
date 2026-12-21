"""Pricing engine: load history, pick the most relevant past quotes, ask OpenAI.

Only the columns needed for pricing are ever read or sent to OpenAI.
Emails, phone numbers and names in the CSVs are never loaded.

History comes from two places:
  * data/Total_quotations_lead.csv   the school-system export (has distances)
  * data/enquiries_clean.csv         the manager's enquiry sheets, made by `python ingest.py`
                                     (vehicle sizes, booked / not booked, some without distance)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from places import place_key, same_place
from prompt import SYSTEM_PROMPT

DATA_PATH = Path(__file__).parent / "data" / "Total_quotations_lead.csv"
ENQUIRIES_PATH = Path(__file__).parent / "data" / "enquiries_clean.csv"

ACCEPTED = {"COMPLETED", "BOOKED", "ACCEPTED"}
USE_COLS = [
    "id", "pickup_location", "dropoff_location", "is_roundtrip",
    "number_of_passengers", "travel_date", "status", "admin_price",
    "total_distance",
]
# Extra columns only the enquiry sheets have. The old export gets these defaults.
EXTRA_DEFAULTS = {"source": "school_system", "price_unit": "trip", "seats": np.nan, "buses": 1, "wheelchair": False}


# ----------------------------------------------------------------- helpers
def coach_class(passengers: int) -> str:
    if passengers <= 20:
        return "small"
    if passengers <= 35:
        return "medium"
    if passengers <= 53:
        return "large"
    return "multi"


# -------------------------------------------------------------------- data
def load_history(path: Path = DATA_PATH, enquiries_path: Path = ENQUIRIES_PATH) -> pd.DataFrame:
    df = pd.read_csv(path, usecols=USE_COLS)
    for col, default in EXTRA_DEFAULTS.items():
        df[col] = default
    if enquiries_path.exists():
        new = pd.read_csv(enquiries_path, usecols=USE_COLS + list(EXTRA_DEFAULTS))
        df = pd.concat([df, new], ignore_index=True)

    df = df.rename(columns={
        "number_of_passengers": "passengers",
        "total_distance": "distance_km",
        "admin_price": "price",
        "is_roundtrip": "round_trip",
    })
    df["price"] = pd.to_numeric(df["price"], errors="coerce")
    df["distance_km"] = pd.to_numeric(df["distance_km"], errors="coerce")
    df["passengers"] = pd.to_numeric(df["passengers"], errors="coerce")
    df["travel_date"] = pd.to_datetime(df["travel_date"], errors="coerce")
    df["status"] = df["status"].astype(str).str.upper().replace({"CANCELED": "CANCELLED"})
    df["round_trip"] = df["round_trip"].astype(str).str.lower().eq("true")
    df["seats"] = pd.to_numeric(df["seats"], errors="coerce")
    df["buses"] = pd.to_numeric(df["buses"], errors="coerce").fillna(1).astype(int)
    df["price_unit"] = df["price_unit"].fillna("trip")
    df["wheelchair"] = df["wheelchair"].astype(str).str.lower().eq("true")
    # Distance is required for the school-system rows, but the enquiry sheets have none
    # for many trips: keep those rather than throw away their price evidence.
    has_distance = df["distance_km"].notna() | (df["source"] != "school_system")
    df = df[(df["price"] > 0) & has_distance & df["passengers"].notna()].copy()
    df["passengers"] = df["passengers"].astype(int)
    df["school_key"] = df["pickup_location"].map(place_key)
    df["dest_key"] = df["dropoff_location"].map(place_key)
    df["coach_class"] = np.where(df["buses"] > 1, "multi", df["passengers"].map(coach_class))
    return df.reset_index(drop=True)


def known_one_way_km(history: pd.DataFrame, school: str, destination: str) -> tuple[float | None, int]:
    """One-way distance for a school and destination we have quoted before, and how many past
    quotes it is based on. History stores the whole booking, so a round trip is halved."""
    h = history[(history["school_key"] == place_key(school)) & (history["dest_key"] == place_key(destination))
                & history["distance_km"].notna()]
    if h.empty:
        return None, 0
    one_way = h["distance_km"] / np.where(h["round_trip"], 2, 1)
    return float(one_way.median()), len(h)


def full_place_name(history: pd.DataFrame, name: str, name_col: str, key_col: str) -> str:
    """The longest-used full address for a place (better for a map lookup than the short name
    shown in the dropdown). A place never quoted before is returned as typed."""
    h = history[history[key_col] == place_key(name)]
    if h.empty:
        return name
    old = h[h["source"] == "school_system"]  # these carry the full map address
    return str((old if len(old) else h)[name_col].mode().iat[0])


# --------------------------------------------------------------- retrieval
@dataclass
class TripRequest:
    school: str
    destination: str
    passengers: int
    distance_km: float
    round_trip: bool
    travel_date: date
    extra_stops: int = 0
    notes: str = ""

    @property
    def coach(self) -> str:
        return coach_class(self.passengers)


def retrieve(history: pd.DataFrame, req: TripRequest, top_n: int = 40) -> pd.DataFrame:
    """Return the top_n most relevant past quotes, best first, with computed fields."""
    h = history.copy()
    school_key, dest_key = place_key(req.school), place_key(req.destination)

    school_cache = {k: same_place(k, school_key) for k in h["school_key"].unique()}
    h["same_school"] = h["school_key"].map(school_cache)
    dest_cache = {k: same_place(k, dest_key) for k in h["dest_key"].unique()}
    h["dest_match"] = h["dest_key"].map(dest_cache).map({True: "same", False: "different"})
    h["same_coach"] = h["coach_class"] == req.coach
    h["same_type"] = h["round_trip"] == req.round_trip

    ref_date = pd.Timestamp(req.travel_date)
    h["age_days"] = (ref_date - h["travel_date"]).dt.days.fillna(365).clip(lower=0).astype(int)
    # Unknown distance (some enquiry-sheet trips) gets a neutral gap, not a perfect or a bad one.
    dist_gap = ((h["distance_km"] - req.distance_km).abs() / max(req.distance_km, 10.0)).fillna(0.5)

    h["score"] = (
        h["same_school"] * 100
        + (h["dest_match"] == "same") * 60
        + h["same_coach"] * 30
        + h["same_type"] * 10
        + h["status"].isin(ACCEPTED) * 5
        - np.minimum(dist_gap, 2.0) * 20
        - h["age_days"] / 365 * 5
    )
    return h.sort_values("score", ascending=False).head(top_n).reset_index(drop=True)


def fallback_estimate(refs: pd.DataFrame, req: TripRequest) -> int | None:
    """Simple code-only estimate: median price of comparable trips."""
    if refs.empty:
        return None
    gap = (refs["distance_km"] - req.distance_km).abs() / max(req.distance_km, 10.0)
    # A trip with no recorded distance still counts if it goes to the same destination.
    unknown_ok = gap.isna() & (refs["dest_match"] == "same")
    pool = refs[refs["same_coach"] & ((gap <= 0.3) | unknown_ok) & refs["status"].isin(ACCEPTED)]
    if len(pool) < 3:
        pool = refs[refs["same_coach"] & ((gap <= 0.5) | unknown_ok)]
    if len(pool) < 3:
        pool = refs.head(10)
    return int(round(float(pool["price"].median())))


def apply_price_ending(price: float, school_history: pd.DataFrame) -> int:
    """Round like the manager: school's usual '...9' ending if it has one, else nearest 10."""
    price = int(round(price))
    accepted = school_history[school_history["status"].isin(ACCEPTED)]
    if len(accepted) >= 3 and (accepted["price"].round().astype(int) % 10 == 9).mean() >= 0.5:
        return int(round((price + 1) / 10.0) * 10 - 1)
    return int(round(price / 10.0) * 10)


# -------------------------------------------------------------------- LLM
def build_user_message(req: TripRequest, refs: pd.DataFrame, fallback: int | None) -> str:
    new_trip = {
        "school": req.school,
        "destination": req.destination,
        "passengers": req.passengers,
        "coach_class": req.coach,
        "distance_km": round(req.distance_km, 1),
        "round_trip": req.round_trip,
        "travel_date": req.travel_date.isoformat(),
        "extra_stops": req.extra_stops,
        "notes": req.notes or "",
        "school_history_count": int(refs["same_school"].sum()),
        "fallback_estimate": fallback,
    }
    reference_rows = [
        {
            "id": int(r.id),
            "same_school": bool(r.same_school),
            "dest_match": r.dest_match,
            "destination": str(r.dropoff_location).split(",")[0],
            "coach_class": r.coach_class,
            "passengers": int(r.passengers),
            "distance_km": None if pd.isna(r.distance_km) else round(float(r.distance_km), 1),
            "vehicle_seats": None if pd.isna(r.seats) else int(r.seats),
            "buses": int(r.buses),
            "price_unit": r.price_unit,
            "round_trip": bool(r.round_trip),
            "age_days": int(r.age_days),
            "status": r.status,
            "price": int(round(r.price)),
        }
        for r in refs.itertuples()
    ]
    return json.dumps(
        {"new_trip": new_trip, "references_best_first": reference_rows},
        ensure_ascii=False,
    )


def ask_openai(user_message: str, api_key: str, model: str) -> dict:
    from openai import OpenAI

    client = OpenAI(api_key=api_key.strip())  # pasted keys often carry a trailing space/newline
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ],
        response_format={"type": "json_object"},
    )
    data = json.loads(resp.choices[0].message.content)
    data["suggested_price"] = int(round(float(data["suggested_price"])))
    data["confidence"] = str(data.get("confidence", "low")).lower()
    data["reference_trip_ids"] = [int(x) for x in data.get("reference_trip_ids", [])]
    data.setdefault("reasoning", "")
    return data
