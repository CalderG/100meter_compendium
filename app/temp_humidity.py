"""Weather at each race: Temp (°C), Humidity (%) and SurfacePressureKPA (kPa) in rankingdata.

The weather comes from Open-Meteo's historical archive (archive-api.open-meteo.com, the ERA5
reanalysis, hourly from 1940), not Weather Underground, whose terms don't allow automated access.
Each venue is placed with Open-Meteo's geocoder (its name, with a US state's two letters at the end
matched to the state, in the venueCountry's country), then its hourly 2 m temperature, relative
humidity and surface pressure (the station-level pressure, as Weather Underground's tables show it,
converted from hPa to kPa) are read for every day it held races, in local time.

Which hours a row's averages cover:
- a venue and date with one round (one round letter in pos: heats, quarterfinals, semifinals or
  finals) gets the whole day's averages, 12 AM to 12 AM;
- a venue and date with more than one round: its later rounds (quarterfinals, semifinals, finals)
  get the averages of 12 PM to 12 AM, and its heats, and rows without a round letter, the whole
  day's.

Everything fetched is kept in two tables, so a run picks up where the last one stopped and the
columns can be put back after rankingdata is reloaded (loader.py recreates it without them):
_weather_venues (each venue's place, or none found) and _weather_days (each venue's daily and
afternoon averages). Open-Meteo's free tier allows 10,000 requests a day (5,000 an hour, 600 a
minute); one request covers up to 14 days at one venue, and the ~55,000 venue-days need about
45,000, so the whole table takes several days of runs. A run paces itself under the hourly limit,
stops at the daily one (or, with --wait, sleeps until it resets), and fills the columns with what
has been fetched so far.

The venues that could not be given weather are listed in a CSV (--csv): those the geocoder could not
place, and those with dates that have no weather data or have not been fetched yet.

    docker compose --profile models build models
    docker compose run --rm -v "${PWD}:/out" models app.temp_humidity --csv /out/weather_missing_venues.csv
    ... --plan          only count what is left to fetch
    ... --apply-only    only fill the columns (and the CSV) from what was fetched before
    ... --limit 100     place at most 100 venues and make at most 100 weather requests (a test run)
    ... --wait          at the daily limit, sleep until it resets and carry on
"""
import argparse
import csv
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, timedelta

from psycopg import sql

from . import countries, fix_mojibake
from .athletes import ROUND_RANK
from .db import connection, get_pool
from .features import WEATHER_COLUMNS
from .sprinter_h2h import DEFAULT_SOURCE_TABLE

log = logging.getLogger("temp_humidity")

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HOURLY = ("temperature_2m", "relative_humidity_2m", "surface_pressure")
WINDOW_DAYS = 14             # the most one request covers at the cost of one call
PACE_SECONDS = 0.75          # 4,800 requests an hour, under the 5,000 limit
HPA_TO_KPA = 0.1
AFTERNOON_FROM = 12          # 12 PM; the afternoon runs to 12 AM (hours 12-23)
LATER_ROUNDS = (1, 2, 3)     # quarterfinals, semifinals, finals in ROUND_RANK
COLUMNS = WEATHER_COLUMNS            # Temp, Humidity, SurfacePressureKPA

# venueCountry codes of countries that no longer exist, for the geocoder's country filter
# (countries.COUNTRIES has no ISO code for them). None: search without a country.
HISTORIC = {"FRG": "DE", "GDR": "DE", "TCH": None, "URS": None, "YUG": None, "AHO": "CW"}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "Washington, D.C.", "FL": "Florida",
    "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
    "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "PR": "Puerto Rico",
}


class DailyLimit(Exception):
    """Open-Meteo's daily request limit is used up."""


# ---- HTTP ---------------------------------------------------------------------------------

_last_request = 0.0


def _get(url, params):
    """GET a JSON response, paced, retrying network errors; waits out the minutely and hourly limits
    and raises DailyLimit at the daily one."""
    global _last_request
    full = f"{url}?{urllib.parse.urlencode(params)}"
    attempt = 0
    while attempt < 6:
        wait = PACE_SECONDS - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()
        try:
            req = urllib.request.Request(full, headers={"User-Agent": "sprintDataSite temp_humidity.py"})
            with urllib.request.urlopen(req, timeout=60) as res:
                body = res.read()
            try:
                return json.loads(body)
            except ValueError:               # an empty or cut-off answer: ask again
                log.warning("Not JSON (%r), retrying", body[:100])
                time.sleep(5 * 2 ** attempt)
                attempt += 1
                continue
        except urllib.error.HTTPError as e:
            try:
                reason = json.load(e).get("reason", "")
            except ValueError:
                reason = ""
            if e.code == 429:
                if "Daily" in reason:
                    raise DailyLimit(reason) from None
                pause = 3600 - time.time() % 3600 + 5 if "Hourly" in reason else 65
                log.warning("%s Waiting %d s.", reason or "Too many requests.", pause)
                time.sleep(pause)
                continue
            if e.code == 400:            # e.g. a date outside the archive
                log.warning("Bad request (%s): %s", reason, full)
                return None
            log.warning("HTTP %s (%s), retrying", e.code, reason)
            time.sleep(5 * 2 ** attempt)
            attempt += 1
            continue
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            # The network being down (the computer asleep, Wi-Fi gone) is waited out, however long.
            log.warning("%s, retrying", e)
            time.sleep(60)
            continue
    raise RuntimeError(f"giving up on {full}")


# ---- cache tables -------------------------------------------------------------------------

def _ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS _weather_venues (
        venue TEXT NOT NULL, country TEXT NOT NULL,
        latitude DOUBLE PRECISION, longitude DOUBLE PRECISION,   -- NULL: no place found
        place TEXT,                                              -- what the geocoder matched
        PRIMARY KEY (venue, country))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS _weather_days (
        venue TEXT NOT NULL, country TEXT NOT NULL, day DATE NOT NULL,
        temp_day DOUBLE PRECISION, humidity_day DOUBLE PRECISION, pressure_day DOUBLE PRECISION,
        temp_pm DOUBLE PRECISION, humidity_pm DOUBLE PRECISION, pressure_pm DOUBLE PRECISION,
        PRIMARY KEY (venue, country, day))""")


def _venue_days(conn):
    """{(venue, venueCountry): sorted race dates}."""
    rows = conn.execute(sql.SQL("""SELECT DISTINCT venue, "venueCountry" AS country, date::date AS day FROM {}
        WHERE venue IS NOT NULL AND "venueCountry" IS NOT NULL""").format(
        sql.Identifier(DEFAULT_SOURCE_TABLE))).fetchall()
    out = defaultdict(list)
    for r in rows:
        out[(r["venue"], r["country"])].append(r["day"])
    return {k: sorted(v) for k, v in out.items()}


# ---- places -------------------------------------------------------------------------------

def _iso2(code):
    if code in HISTORIC:
        return HISTORIC[code]
    entry = countries.COUNTRIES.get(code)
    return entry[0].upper() if entry and entry[0] else None


def _queries(venue, country):
    """(search text, US state or None) to try, best first."""
    name = fix_mojibake.repair(venue).strip()
    out = []
    state = None
    m = re.fullmatch(r"(.+?)\s+([A-Z]{2})", name)
    if m and country == "USA" and m.group(2) in US_STATES:
        name, state = m.group(1), US_STATES[m.group(2)]
    out.append(name)
    # "Rieti (Stadio Guidobaldi)", "Paris/Saint-Denis", "Kingston, JAM": the town alone.
    short = re.split(r"\s*[(/,]", name)[0].strip()
    if short and short != name:
        out.append(short)
    words = name.split()
    if len(words) > 1 and words[0] not in out:     # "Saint Dizier" also as "Saint-Dizier"
        out.append("-".join(words))
    return [(q, state) for q in dict.fromkeys(out)]


def geocode(venue, country):
    """(latitude, longitude, matched place) or None."""
    iso = _iso2(country)
    for query, state in _queries(venue, country):
        params = {"name": query, "count": 10, "language": "en", "format": "json"}
        if iso:
            params["countryCode"] = iso
        results = (_get(GEOCODE_URL, params) or {}).get("results") or []
        if state:
            results = [r for r in results if r.get("admin1") == state]
        if results:
            r = results[0]                 # the geocoder ranks by population
            place = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country_code")) if x)
            return r["latitude"], r["longitude"], place
    return None


def _plain(text):
    """Text without accents (Pölten -> Polten), for the geocoder and for comparing region names."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def load_aliases(path):
    """{(venue, venueCountry): (queries, ISO country or None, admin1 or None)} from an aliases CSV:
    venue and venueCountry as in weather_missing_venues.csv, queries the names to search for in
    order (separated by ;), country the ISO code to search in (it may differ from venueCountry:
    MQ for Martinique, PL for a Polish venue filed under USA), and admin1 the state or region a
    result must be in (a US venue's state, spelled out). A venue with no queries is one that could
    not be identified (its note says why); it is listed but not looked up."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {(r["venue"], r["venueCountry"]): ([q.strip() for q in r["queries"].split(";") if q.strip()],
                                                  r["country"].strip() or None, r["admin1"].strip() or None)
                for r in csv.DictReader(f)}


def geocode_alias(queries, iso, admin1):
    """(latitude, longitude, matched place, query) for the first query with a result, or None."""
    for query in queries:
        # With a region to match, ask for the most results the geocoder gives (100): a common name
        # (Franklin, Jackson) has more than 10 places in the country before the right state's.
        params = {"name": _plain(query), "count": 100 if admin1 else 10, "language": "en", "format": "json"}
        if iso:
            params["countryCode"] = iso
        results = (_get(GEOCODE_URL, params) or {}).get("results") or []
        if admin1:
            results = [r for r in results if _plain(r.get("admin1") or "").lower() == _plain(admin1).lower()]
        if results:
            r = results[0]                 # the geocoder ranks by population
            place = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country_code")) if x)
            return r["latitude"], r["longitude"], place, query
    return None


def place_aliases(conn, aliases, check=False):
    """Place the venues the geocoder could not place under their own name, with their aliases.
    check: only print what each alias finds, without saving it."""
    todo = [(r["venue"], r["country"]) for r in conn.execute(
        "SELECT venue, country FROM _weather_venues WHERE latitude IS NULL ORDER BY venue")]
    placed, missing, no_alias, unidentified = 0, [], [], []
    for venue, country in todo:
        alias = aliases.get((fix_mojibake.repair(venue), country))
        if alias is None:
            no_alias.append(f"{fix_mojibake.repair(venue)} ({country})")
            continue
        if not alias[0]:
            unidentified.append(f"{fix_mojibake.repair(venue)} ({country})")
            continue
        found = geocode_alias(*alias)
        if found is None:
            missing.append(f"{fix_mojibake.repair(venue)} ({country}): {'; '.join(alias[0])}")
            continue
        lat, lon, place, query = found
        log.info("%-32s %s -> %s [%s] (%.3f, %.3f)", fix_mojibake.repair(venue), country, place, query, lat, lon)
        if not check:
            conn.execute("UPDATE _weather_venues SET latitude = %s, longitude = %s, place = %s "
                         "WHERE venue = %s AND country = %s", (lat, lon, f"{place} (alias {query})", venue, country))
            conn.commit()
        placed += 1
    log.info("Aliases: %d venues placed, %d not found, %d unidentified, %d without an alias",
             placed, len(missing), len(unidentified), len(no_alias))
    for m in unidentified:
        log.info("  unidentified: %s", m)
    for m in missing:
        log.info("  not found: %s", m)
    for m in no_alias:
        log.info("  no alias: %s", m)


def place_venues(conn, venue_days, limit=None):
    have = {(r["venue"], r["country"]) for r in conn.execute("SELECT venue, country FROM _weather_venues")}
    todo = [k for k in venue_days if k not in have][:limit]
    log.info("Placing %d venues (%d placed before)", len(todo), len(have))
    for i, (venue, country) in enumerate(todo, 1):
        found = geocode(venue, country)
        conn.execute("INSERT INTO _weather_venues VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                     (venue, country, *(found or (None, None, None))))
        conn.commit()
        if i % 100 == 0:
            log.info("  %d / %d venues placed", i, len(todo))


# ---- weather ------------------------------------------------------------------------------

def _windows(days):
    """The days in runs that each fit in one request: (first, last, days in it)."""
    out, start, group = [], None, []
    for d in days:
        if start is None or d - start >= timedelta(days=WINDOW_DAYS):
            if group:
                out.append((start, group[-1], group))
            start, group = d, []
        group.append(d)
    if group:
        out.append((start, group[-1], group))
    return out


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _averages(hourly, wanted):
    """{day: (temp, humidity, pressure) over the whole day, then over 12 PM-12 AM} for the wanted days."""
    by_day = defaultdict(list)
    for t, temp, hum, pres in zip(hourly["time"], *(hourly[v] for v in HOURLY)):
        by_day[date.fromisoformat(t[:10])].append((int(t[11:13]), temp, hum, pres))
    out = {}
    for d in wanted:
        hours = by_day.get(d, [])
        pm = [h for h in hours if h[0] >= AFTERNOON_FROM]
        row = []
        for part in (hours, pm):
            temp, hum, pres = (_mean(h[i] for h in part) for i in (1, 2, 3))
            row += [temp, hum, pres * HPA_TO_KPA if pres is not None else None]
        out[d] = row
    return out


def fetch_weather(conn, venue_days, limit=None, wait=False):
    places = {(r["venue"], r["country"]): (r["latitude"], r["longitude"])
              for r in conn.execute("SELECT * FROM _weather_venues WHERE latitude IS NOT NULL")}
    have = defaultdict(set)
    for r in conn.execute("SELECT venue, country, day FROM _weather_days"):
        have[(r["venue"], r["country"])].add(r["day"])
    jobs = [(key, w) for key, days in venue_days.items() if key in places
            for w in _windows([d for d in days if d not in have[key]])]
    log.info("%d requests to make for the weather", len(jobs))
    if limit is not None:
        jobs = jobs[:limit]
    done = 0
    for (venue, country), (first, last, days) in jobs:
        lat, lon = places[(venue, country)]
        params = {"latitude": lat, "longitude": lon, "start_date": first.isoformat(),
                  "end_date": last.isoformat(), "hourly": ",".join(HOURLY),
                  "temperature_unit": "celsius", "timezone": "auto"}
        while True:
            try:
                data = _get(ARCHIVE_URL, params)
                break
            except RuntimeError as e:        # the server kept failing: leave these days for the next run
                log.warning("%s; skipped", e)
                data = False
                break
            except DailyLimit as e:
                if not wait:
                    log.warning("%s Stopping; run again tomorrow to carry on (%d requests left).",
                                e, len(jobs) - done)
                    return False
                log.warning("%s Sleeping an hour.", e)
                time.sleep(3600)
        if data is False:
            continue
        averages =_averages(data["hourly"], days) if data and data.get("hourly") else {d: [None] * 6 for d in days}
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO _weather_days VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                            [(venue, country, d, *row) for d, row in averages.items()])
        conn.commit()
        done += 1
        if done % 250 == 0:
            log.info("  %d / %d requests", done, len(jobs))
    return True


# ---- rankingdata --------------------------------------------------------------------------

def apply(conn):
    """Fill Temp, Humidity and SurfacePressureKPA in rankingdata from _weather_days."""
    t = sql.Identifier(DEFAULT_SOURCE_TABLE)
    conn.execute(sql.SQL("ALTER TABLE {} {}").format(t, sql.SQL(", ").join(
        sql.SQL("ADD COLUMN IF NOT EXISTS {} DOUBLE PRECISION").format(sql.Identifier(c)) for c in COLUMNS)))
    # As features.upgrade: this UPDATE touches every row, and the update trigger would refresh them all.
    trigger = sql.Identifier(f"{DEFAULT_SOURCE_TABLE}_features_upd")
    conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(t, trigger))
    conn.execute(sql.SQL("""
        WITH r AS (SELECT _row_id, venue, "venueCountry" AS country, date::date AS day, {rank} AS rr FROM {t}),
        rounds AS (SELECT venue, day, count(DISTINCT rr) AS n FROM r GROUP BY 1, 2),
        s AS (SELECT r._row_id, (n.n > 1 AND r.rr IN (1, 2, 3)) AS pm, w.*
              FROM r JOIN rounds n USING (venue, day)
              LEFT JOIN _weather_days w ON w.venue = r.venue AND w.country = r.country AND w.day = r.day)
        UPDATE {t} x SET
            "Temp" = round((CASE WHEN s.pm THEN s.temp_pm ELSE s.temp_day END)::numeric, 1),
            "Humidity" = round((CASE WHEN s.pm THEN s.humidity_pm ELSE s.humidity_day END)::numeric, 1),
            "SurfacePressureKPA" = round((CASE WHEN s.pm THEN s.pressure_pm ELSE s.pressure_day END)::numeric, 2)
        FROM s WHERE x._row_id = s._row_id""").format(t=t, rank=sql.SQL(ROUND_RANK)))
    # TimeCorrected-Pressure (a generated column) follows the weather by itself; the -Pressure
    # variants built from it (features.py) are refreshed here, with the trigger still off so the
    # refresh's own UPDATE doesn't set it off again.
    refresh = f"{DEFAULT_SOURCE_TABLE}_refresh_features"
    if conn.execute("SELECT 1 FROM pg_proc WHERE proname = %s", (refresh,)).fetchone():
        conn.execute(sql.SQL("SELECT {}(NULL)").format(sql.Identifier(refresh)))
    conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(t, trigger))
    filled = conn.execute(sql.SQL('SELECT count(*) AS n, count("Temp") AS w FROM {}').format(t)).fetchone()
    conn.commit()
    log.info("Weather on %d of %d rows", filled["w"], filled["n"])


def write_missing(conn, venue_days, path):
    """The venues without weather for all their dates: why, and how many dates are missing."""
    places = {(r["venue"], r["country"]): r for r in conn.execute("SELECT * FROM _weather_venues")}
    got, empty = defaultdict(set), defaultdict(set)
    for r in conn.execute("SELECT venue, country, day, temp_day FROM _weather_days"):
        (got if r["temp_day"] is not None else empty)[(r["venue"], r["country"])].add(r["day"])
    rows = conn.execute(sql.SQL("""SELECT venue, "venueCountry" AS country, count(*) AS n FROM {}
        GROUP BY 1, 2""").format(sql.Identifier(DEFAULT_SOURCE_TABLE))).fetchall()
    races = {(r["venue"], r["country"]): r["n"] for r in rows}
    out = []
    for key, days in sorted(venue_days.items()):
        place = places.get(key)
        missing = [d for d in days if d not in got[key]]
        if not missing:
            continue
        if place is None:
            reason = "not looked up yet"
        elif place["latitude"] is None:
            reason = "location not found"
        else:
            no_data = sum(d in empty[key] for d in missing)
            pending = len(missing) - no_data
            reason = "; ".join(x for x in (f"no weather data for {no_data} dates" if no_data else "",
                                           f"{pending} dates not fetched yet" if pending else "") if x)
        out.append({"venue": fix_mojibake.repair(key[0]), "venueCountry": key[1], "rows": races.get(key, 0),
                    "dates": len(days), "dates_missing": len(missing), "reason": reason,
                    "matched_place": place["place"] if place else None,
                    "first_missing": missing[0].isoformat(), "last_missing": missing[-1].isoformat()})
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(out[0]) if out else ["venue"])
        writer.writeheader()
        writer.writerows(out)
    log.info("%d venues without full weather written to %s", len(out), path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", default="weather_missing_venues.csv", help="where to list the venues without weather")
    parser.add_argument("--plan", action="store_true", help="only count what is left to fetch")
    parser.add_argument("--apply-only", action="store_true", help="only fill the columns and the CSV from the cache")
    parser.add_argument("--limit", type=int, help="place at most this many venues and make at most this many weather requests")
    parser.add_argument("--wait", action="store_true", help="at the daily limit, sleep until it resets")
    parser.add_argument("--aliases", help="a CSV of other names for the venues the geocoder could not place "
                                          "(weather_venue_aliases.csv), tried before fetching the weather")
    parser.add_argument("--check-aliases", action="store_true",
                        help="only print what each alias finds (with --aliases), saving nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    with connection() as conn:
        _ensure_tables(conn)
        conn.commit()
        venue_days = _venue_days(conn)
        log.info("%d venues, %d venue-days", len(venue_days), sum(map(len, venue_days.values())))
        if args.plan:
            placed = {(r["venue"], r["country"]) for r in conn.execute("SELECT venue, country FROM _weather_venues")}
            have = defaultdict(set)
            for r in conn.execute("SELECT venue, country, day FROM _weather_days"):
                have[(r["venue"], r["country"])].add(r["day"])
            requests = sum(len(_windows([d for d in days if d not in have[k]])) for k, days in venue_days.items())
            log.info("To place: %d venues (1-3 requests each); weather: at most %d requests",
                     len(venue_days.keys() - placed), requests)
            return
        if args.aliases and args.check_aliases:
            place_aliases(conn, load_aliases(args.aliases), check=True)
            return
        if not args.apply_only:
            try:
                place_venues(conn, venue_days, args.limit)
                if args.aliases:
                    place_aliases(conn, load_aliases(args.aliases))
                fetch_weather(conn, venue_days, args.limit, args.wait)
            except DailyLimit as e:
                log.warning("%s Stopping; run again tomorrow to carry on.", e)
            except Exception:
                # Whatever stopped the run, what was fetched still goes into rankingdata and the CSV.
                log.exception("The run stopped early; filling the columns with what was fetched")
                conn.rollback()
        apply(conn)
        write_missing(conn, venue_days, args.csv)


if __name__ == "__main__":
    try:
        main()
    finally:
        get_pool().close()
