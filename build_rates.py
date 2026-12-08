#!/usr/bin/env python3
"""Build rates.json for the Monthly iOS app from the Optimal Blue indices on FRED.

Run three times a day by .github/workflows/refresh.yml. FRED_KEY is optional
but strongly wanted: with it the feed has two independent paths to the data.
Writes nothing and exits non-zero on any problem, so a bad run leaves the last
good rates.json in place rather than publishing junk to the app.
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
API = "https://api.stlouisfed.org/fred/series/observations"

# id in the feed -> (FRED series, display name, term in years)
SERIES = [
    ("30f", "OBMMIC30YF", "30-year fixed", 30),
    ("15f", "OBMMIC15YF", "15-year fixed", 15),
]

ATTRIBUTION = (
    "Source: Optimal Blue Mortgage Market Indices (OBMMIC30YF, OBMMIC15YF), "
    "retrieved from FRED, Federal Reserve Bank of St. Louis."
)

# A year of trading days plus slack, so the 52-week range and year-ago figure are real.
LOOKBACK_DAYS = 420
HISTORY_POINTS = 250


def _get(url: str) -> bytes:
    """GET with retries.

    FRED's graph CSV export intermittently stalls -- a single read timeout on
    2026-11-05 skipped a day of rates, and the stall then persisted for four
    weeks. One attempt is not enough; these are cheap requests.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "monthly-rates/1.0"})
    last = None
    for attempt in range(4):
        if attempt:
            time.sleep(5 * attempt)          # 5s, 10s, 15s
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                return r.read()
        except Exception as e:                # noqa: BLE001 -- retry anything transient
            last = e
            print(f"  attempt {attempt + 1}/4 failed: {e}", file=sys.stderr)
    raise RuntimeError(f"all 4 attempts failed: {last}")


def _point(day: str, raw: str) -> dict | None:
    """One observation, or None if FRED has no value for that day."""
    day, raw = day.strip(), raw.strip()
    if raw in (".", "", "NA") or len(day) != 10:
        return None
    try:
        return {"date": day, "value": round(float(raw), 3)}
    except ValueError:
        return None


def fetch_csv(series_id: str, start: str) -> list[dict]:
    """FRED's graph CSV export. Needs no API key."""
    q = urllib.parse.urlencode({"id": series_id, "cosd": start})
    text = _get(f"{CSV}?{q}").decode("utf-8-sig", "replace")

    rows = [r for r in text.splitlines() if r.strip()]
    if len(rows) < 2:
        raise RuntimeError(f"CSV had {len(rows)} line(s)")

    points = []
    for row in rows[1:]:                      # row 0 is the header
        cells = row.split(",")
        if len(cells) < 2:
            continue
        if (p := _point(cells[0], cells[1])) is not None:
            points.append(p)
    return points


def fetch_api(series_id: str, start: str, key: str) -> list[dict]:
    """The documented FRED API, on a different host from the CSV export."""
    q = urllib.parse.urlencode(
        {
            "series_id": series_id,
            "api_key": key,
            "file_type": "json",
            "observation_start": start,
            "sort_order": "asc",
        }
    )
    payload = json.loads(_get(f"{API}?{q}"))
    points = []
    for o in payload.get("observations", []):
        if (p := _point(o.get("date", ""), str(o.get("value", "")))) is not None:
            points.append(p)
    return points


def fetch(series_id: str, key: str) -> list[dict]:
    """Two independent paths to the same numbers.

    The keyless CSV export stalled for four straight weeks in Nov 2026 and the
    feed went stale without anyone noticing. When a key is configured the
    documented API goes first -- it is a different host, and it is the
    interface the St. Louis Fed asks automated clients to use. The CSV export
    stays as the fallback so the feed still works if the key is ever revoked.
    """
    start = (date.today() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    attempts = []

    if key:
        order = [("FRED API", lambda: fetch_api(series_id, start, key)),
                 ("keyless CSV export", lambda: fetch_csv(series_id, start))]
    else:
        order = [("keyless CSV export", lambda: fetch_csv(series_id, start))]

    for label, call in order:
        try:
            points = call()
            if len(points) >= 30:
                print(f"{series_id}: {len(points)} observations via the {label}")
                return points
            attempts.append(f"{label} returned only {len(points)} observations")
        except Exception as e:                # noqa: BLE001 -- try the next source
            attempts.append(f"{label}: {e}")
        print(f"{series_id}: {attempts[-1]}", file=sys.stderr)

    hint = "" if key else "; set FRED_KEY to add the API as a second source"
    raise RuntimeError(f"{series_id}: every source failed ({'; '.join(attempts)}){hint}")


def value_nearest(points: list[dict], target: date) -> float:
    return min(points, key=lambda p: abs(datetime.strptime(p["date"], "%Y-%m-%d").date() - target))["value"]


def pack(feed_id: str, series_id: str, name: str, term: int, key: str) -> dict:
    points = fetch(series_id, key)
    # Guard here rather than in fetch(): this is where the data gets indexed.
    if len(points) < 30:
        raise RuntimeError(f"{series_id}: only {len(points)} usable observations")
    latest = datetime.strptime(points[-1]["date"], "%Y-%m-%d").date()
    window = [
        p for p in points
        if datetime.strptime(p["date"], "%Y-%m-%d").date() > latest - timedelta(days=365)
    ]
    values = [p["value"] for p in window] or [points[-1]["value"]]
    return {
        "id": feed_id,
        "name": name,
        "term": term,
        "current": points[-1]["value"],
        "previous": points[-2]["value"],
        "yearAgo": value_nearest(points, latest - timedelta(days=365)),
        "history": points[-HISTORY_POINTS:],
        "rangeLow": min(values),
        "rangeHigh": max(values),
    }


def main() -> int:
    key = os.environ.get("FRED_KEY", "").strip()
    if not key:
        print("FRED_KEY is not set: running with a single source.", file=sys.stderr)

    try:
        products = [pack(fid, sid, name, term, key) for fid, sid, name, term in SERIES]
    except Exception as e:                      # network, shape, or sanity failure
        print(f"refresh failed: {e}", file=sys.stderr)
        return 1

    # Every product should be quoting the same day; if they drift, use the older one
    # so the app never shows a date it has no data for.
    as_of = min(p["history"][-1]["date"] for p in products)

    # Deliberately no fetch timestamp: the workflow commits only when this file
    # changes, and a timestamp would make every run look like new data.
    feed = {
        "source": "Optimal Blue",
        "asOf": as_of,
        "cadence": "daily",
        "attribution": ATTRIBUTION,
        "products": products,
    }

    with open("rates.json", "w") as f:
        json.dump(feed, f, separators=(",", ":"))
        f.write("\n")

    print(f"wrote rates.json as of {as_of}: " + ", ".join(f"{p['id']}={p['current']}" for p in products))
    return 0


if __name__ == "__main__":
    sys.exit(main())
