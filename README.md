# Coach Quote Price Assistant

Streamlit app that suggests a coach quote price from past quotes (`data/Total_quotations_lead.csv`) using OpenAI.

## Run

```powershell
.\.venv\Scripts\streamlit run app.py
```

Copy `.env.example` to `.env` and fill in `OPENAI_API_KEY`. The app has no key box: the key stays on the server.

## Data

| File | What it is |
| --- | --- |
| `data/Total_quotations_lead.csv` | School-system export. Has distances. |
| `data/enquiries_archive_2026.csv`, `data/enquiries_current.csv` | The manager's enquiry sheets (free text). |
| `data/enquiries_clean.csv` | Generated from the two sheets by `python ingest.py`. Do not edit by hand. |

After the manager sends newer sheets, replace the two enquiry CSVs and run:

```powershell
python ingest.py
```

`ingest.py` needs only the standard library. It reads school, date, passengers, details, price
and status, and never touches names, phone numbers or emails. It drops trips already in the
school-system export (same school, date, destination and price), so nothing is counted twice,
and it prints what it skipped and why. A different price for the same trip is kept: it is
another vehicle size the manager quoted.

Things the parser decides, so check them if a result looks odd:

- `YES / TRIP ID` in the Status column (later archive rows) is read as booked.
- Blank-status extra price lines for the same enquiry are read as quoted, not booked.
- Free trips, per-seat prices and train tickets are skipped. Weekly swimming prices are kept and marked `week`.
- Distance is copied from the school-system export when the same school and destination is in it, otherwise left blank.

## Distance

The distance box fills itself when the school, destination or "Round trip" changes, and can still be
overwritten. `engine.known_one_way_km` uses past quotes for the same school and destination first
(halving round trips, then doubling again if "Round trip" is ticked). Otherwise `distance.py` looks the
places up on OpenStreetMap (Nominatim for coordinates, OSRM for the road distance), free and without a key.
Only the two place names are sent. If a place can't be found, the app says so and the distance is typed by hand.
The public map services are for light use, which suits a test; for heavy use switch to a paid maps API.

## How it works

1. `engine.py` loads the history from both sources, scores every past quote against the new trip
   (same school, same destination, vehicle size, distance, recency) and keeps the best 40.
   Vehicle size comes from the client's fleet list (`data/fleet_sizes.csv`): a group needs the smallest
   fleet vehicle with enough seats, and a group bigger than the biggest vehicle (85) needs several.
   Past trips use the vehicle the sheet says was quoted, otherwise the one their group size needed.
   School and place names are matched through `places.py`, so "SCS" and
   "Skibbereen Community School, Gortnaclohy…" count as the same school.
2. Those quotes plus the new trip go to OpenAI with the prompt in `prompt.py`.
3. The answer is rounded to the school's usual price ending in code.
4. The app also shows a code-only estimate (median of comparable trips) for comparison.

Only trip details and prices are sent to OpenAI. Emails, phone numbers and names are never loaded.
Note: `data/` contains customer data, keep it out of shared folders.

## Deploy (Render)

Vercel cannot run Streamlit, so this is set up for Render (Railway works the same way).

1. Put the project in a **private** GitHub repo. `.gitignore` already keeps `.env`, `.venv` and the two
   raw enquiry sheets (which hold names, emails and phones) out of it. The app only needs
   `data/Total_quotations_lead.csv` and `data/enquiries_clean.csv`, and those do go in the repo,
   which is why it must be private.
2. In Render: New, Blueprint, pick the repo. It reads `render.yaml`.
3. Set `OPENAI_API_KEY` (Render: environment variable; Streamlit Cloud: Settings, Secrets). Never write it into a file.
4. Share the Render URL with the team. The site has no login, so anyone with the link can open it.

On Railway: same repo, start command
`streamlit run app.py --server.port $PORT --server.address 0.0.0.0 --server.headless true`,
and set the same variable.

To update the data: re-run `python ingest.py`, commit `data/enquiries_clean.csv`, push.
