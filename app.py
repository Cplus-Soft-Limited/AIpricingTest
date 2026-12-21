import os
from datetime import date

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

import distance
import engine

load_dotenv()

st.set_page_config(page_title="Coach Quote Price Assistant", page_icon="🚌", layout="wide")


@st.cache_data
def get_history() -> pd.DataFrame:
    return engine.load_history()


@st.cache_data(ttl=7 * 24 * 3600, show_spinner=False)
def map_km(origin: str, destination: str) -> float:
    """One-way road distance from the map. A failure raises, so it is not cached."""
    return distance.road_km(origin, destination)


def name_options(df: pd.DataFrame, name_col: str, key_col: str) -> list[str]:
    """One entry per place (the old export and the sheets spell the same school differently),
    most-used first, shown by its commonest short name."""
    df = df[df[key_col] != ""]
    short = df[name_col].map(lambda x: str(x).split(",")[0].strip())
    names = short.groupby(df[key_col]).agg(lambda s: s.mode().iat[0])
    return [names[k] for k in df[key_col].value_counts().index]


history = get_history()
schools = name_options(history, "pickup_location", "school_key")
destinations = name_options(history, "dropoff_location", "dest_key")


def combo(label: str, options: list[str], key: str) -> str:
    """Select from history, or type a new value (when this Streamlit supports it)."""
    try:
        value = st.selectbox(label, options, index=None, accept_new_options=True,
                             placeholder="Select or type...", key=key)
    except TypeError:
        value = st.selectbox(label, options, key=key)
    return value or ""


# ----------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Settings")
    # The key lives on the server only (Streamlit Secrets when hosted, .env when run locally).
    # Never put it in a widget: widget values are sent to the browser.
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        try:
            api_key = str(st.secrets.get("OPENAI_API_KEY", "")).strip()
        except Exception:  # no secrets file (local run without one)
            api_key = ""
    st.caption("OpenAI key: set on the server." if api_key else "OpenAI key: not set on the server.")
    model = st.text_input("Model", value=os.getenv("OPENAI_MODEL", "gpt-4o"))
    top_n = st.slider("Past quotes sent to OpenAI", 10, 80, 40, step=5)
    by_source = history["source"].value_counts()
    st.caption(f"History loaded: {len(history)} priced quotes "
               f"({by_source.get('school_system', 0)} from the school system, "
               f"{len(history) - by_source.get('school_system', 0)} from the enquiry sheets). "
               "Only trip details and prices are sent to OpenAI, never emails or phone numbers.")

# -------------------------------------------------------------------- form
st.title("🚌 Coach Quote Price Assistant")
st.write("Enter the trip details to get a suggested quote based on past quotes.")

col1, col2 = st.columns(2)
with col1:
    school = combo("Pick-up (school)", schools, "school")
    destination = combo("Drop-off (destination)", destinations, "destination")
    travel_date = st.date_input("Travel date", value=date.today())
    round_trip = st.checkbox("Round trip", value=True)
def auto_distance(school: str, destination: str, round_trip: bool) -> tuple[float | None, str]:
    """Whole-booking distance for the picked places, and where it came from.
    Past quotes first (same school and destination), otherwise the map."""
    one_way, n = engine.known_one_way_km(history, school, destination)
    source = f"Distance taken from {n} past quote{'s' if n != 1 else ''} for this school and destination."
    if one_way is None:
        try:
            one_way = map_km(engine.full_place_name(history, school, "pickup_location", "school_key"),
                             engine.full_place_name(history, destination, "dropoff_location", "dest_key"))
            source = "Distance worked out from the map (road distance, please check it)."
        except distance.DistanceError:
            return None, "Could not work out the distance for these places, please type it."
    return round(one_way * (2 if round_trip else 1)), source


# Fill the distance when the school, destination or round-trip choice changes. The box stays
# editable: a typed value is kept until one of those three changes again.
st.session_state.setdefault("distance_km", 50.0)
trip_key = (school, destination, round_trip)
if school and destination and st.session_state.get("trip_key") != trip_key:
    st.session_state["trip_key"] = trip_key
    with st.spinner("Working out the distance..."):
        km, st.session_state["distance_note"] = auto_distance(school, destination, round_trip)
    if km:
        st.session_state["distance_km"] = float(min(max(km, 1), 3000))

with col2:
    passengers = st.number_input("Passengers (students + teachers)", min_value=1, max_value=300, value=30)
    vehicle_choice = st.selectbox(
        "Vehicle size", [None] + engine.FLEET,
        format_func=lambda s: "Automatic (smallest that fits)" if s is None else f"{s} seats",
        help="Leave on Automatic to use the smallest fleet vehicle that fits the group. "
             "Pick a size to price a bigger or smaller vehicle, for example a 59-seater for 30 people.")
    distance_km = st.number_input("Total distance (km, whole booking)", min_value=1.0, max_value=3000.0,
                                  step=1.0, key="distance_km",
                                  help="Filled in automatically when you pick the school and destination. "
                                       "You can overwrite it. For a round trip it includes both legs.")
    if st.session_state.get("distance_note"):
        st.caption(st.session_state["distance_note"])
    extra_stops = st.number_input("Extra stops", min_value=0, max_value=10, value=0)
    notes = st.text_input("Special requests (optional)", placeholder="e.g. wheelchair access, sports gear")

go = st.button("Calculate price", type="primary", disabled=not (school and destination))

# ------------------------------------------------------------------ result
if go:
    req = engine.TripRequest(
        school=school, destination=destination, passengers=int(passengers),
        distance_km=float(distance_km), round_trip=round_trip, travel_date=travel_date,
        extra_stops=int(extra_stops), notes=notes, vehicle_choice=vehicle_choice,
    )
    refs = engine.retrieve(history, req, top_n=top_n)
    baseline = engine.fallback_estimate(refs, req)
    school_history = refs[refs["same_school"]]
    n_same = int(refs["same_school"].sum())
    n_dest = int((refs["dest_match"] == "same").sum())

    st.divider()
    why = "chosen" if vehicle_choice else f"smallest in the fleet that fits {req.passengers}"
    st.caption(f"Vehicle priced: **{req.coach}** ({why}) · "
               f"{n_same} past quotes for this school · "
               f"{n_dest} past quotes to this destination (within the selected set)")

    result = None
    if api_key:
        with st.spinner("Asking OpenAI..."):
            try:
                result = engine.ask_openai(engine.build_user_message(req, refs, baseline), api_key, model)
            except Exception as exc:  # network, auth, bad JSON...
                cause = f" ({exc.__cause__})" if exc.__cause__ else ""
                st.error(f"OpenAI request failed: {exc}{cause}")
    else:
        st.info("No OpenAI API key is set on the server, so only the code-only estimate is shown. "
                "Add OPENAI_API_KEY to the app's Secrets (or to .env when running locally).")

    left, right = st.columns(2)
    if result:
        final = engine.apply_price_ending(result["suggested_price"], school_history)
        left.metric("Suggested price", f"€{final}")
        right.metric("Confidence", result["confidence"].capitalize())
        st.write(f"**Why:** {result['reasoning']}")
        if baseline is not None:
            st.caption(f"Code-only estimate (median of comparable trips): €{baseline}. "
                       f"OpenAI raw answer before rounding: €{result['suggested_price']}.")
    elif baseline is not None:
        left.metric("Code-only estimate", f"€{engine.apply_price_ending(baseline, school_history)}")

    used = set(result["reference_trip_ids"]) if result else set()
    table = refs[["id", "pickup_location", "dropoff_location", "passengers", "vehicle_seats", "distance_km",
                  "round_trip", "status", "price", "price_unit", "travel_date", "source", "score"]].copy()
    table.insert(0, "used", table["id"].isin(used))
    table["travel_date"] = table["travel_date"].dt.date
    table["score"] = table["score"].round(1)
    st.subheader("Past quotes considered")
    st.dataframe(table, width="stretch", hide_index=True)
