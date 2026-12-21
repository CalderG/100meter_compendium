"""Leaderboards over a period: a whole season (calendar year) or a custom date range.

Four lists, each with Sprinter, Country and Date of Birth:

- bests(): every athlete's best mark in the period, fastest first, wind-legal only (wind <= 2.0 m/s,
  the rule features.py's SeasonBest uses) or at any wind, or time-corrected (for a season,
  SeasonBest_Corrected; for a date range, the fastest time-corrected result), shown with a wind of
  0.0. Its row gives the wind, the country the athlete ran for, the place (the first number in pos),
  the round, venue with its country's code (venueCountry) and date; an athlete who ran their best more than once is listed with the first time. Ties
  are listed lower wind first.
- ratings(): the Glicko rating after each athlete's last rated race in the period (rating_history in
  glicko_rankings), highest first.
- averages(): the mean of each athlete's results in the period, each to the hundredth as the athlete
  page's FTA takes them, raw or time-corrected, fastest first. With finals=True, finals only.
- sub10(): each athlete's percentage of sub-10 runs in the period, highest first: for a season,
  Sub10Rate-Regular-Seasonal or Sub10Rate-Time-Corrected-Seasonal on their last row of it; for a
  date range, the share of their results in it with is_sub10_windlegal or is_sub10_time_corrected,
  the flags those columns average. With finals=True, the same over the athlete's finals only.

peaks() gives one athlete's best rank, over time, on three of these lists (their PB, FFTA and STF%).

For a season, averages() and sub10() list only athletes with at least FTA_MIN_RACES results; a date
range has no minimum, since it may end before enough races could have been run. Rank starts at 1 and
equal values share it. Country is the athlete's last race of the period, except in bests(), where it
is the best mark's. Name and date of birth are the athlete index's (athletes.py). Season lists are
cached per worker like the index, until the race table is reloaded or the ratings are rebuilt; the
last few date ranges are cached too.
"""
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
from operator import itemgetter

import psycopg
from psycopg import sql

from . import athletes, countries, fix_mojibake, glicko_db, h2h_network
from .db import connection
from .h2h_network import CACHE_SECONDS, LEGAL_WIND
from .schema import ValidationError
from .sprinter_h2h import DEFAULT_SOURCE_TABLE

WINDS = ("legal", "all", "corrected")
FTA_MODES = ("raw", "corrected")
# For a season, the finishing time averages and sub-10 percentages list only athletes with at least
# this many results in it.
FTA_MIN_RACES = 3
# Date ranges kept per worker, besides every season asked for.
RANGES_CACHED = 32

# Athletes' peaks (peaks()) kept per worker.
PEAKS_CACHED = 256

_cache = {"key": None, "built": 0.0, "years": None, "records": None, "lists": {}, "ranges": OrderedDict(),
          "marks": None, "peaks": OrderedDict()}
_lock = threading.Lock()


@dataclass(frozen=True)
class Period:
    start: str                  # YYYY-MM-DD, the first day included (dates in both databases are text)
    end: str                    # YYYY-MM-DD, the last day included
    season: str | None = None   # the year, when the period is that whole season


def season_period(year):
    return Period(f"{year}-01-01", f"{year}-12-31", year)


def date_range(start, end):
    """The period from start to end (YYYY-MM-DD, either order); a whole calendar year with results is
    that season."""
    try:
        a, b = sorted((date.fromisoformat(start), date.fromisoformat(end)))
    except (TypeError, ValueError):
        raise ValidationError("from and to must be dates (YYYY-MM-DD)") from None
    if a.year == b.year and (a.month, a.day) == (1, 1) and (b.month, b.day) == (12, 31) and str(a.year) in years():
        return season_period(str(a.year))
    return Period(a.isoformat(), b.isoformat())


def _fresh():
    """The cache, emptied first when the race table or ratings have changed or it is too old."""
    key, now = h2h_network._versions(), time.monotonic()
    if _cache["key"] != key or now - _cache["built"] >= CACHE_SECONDS:
        _cache.update(key=key, built=now, years=None, records=None, lists={}, ranges=OrderedDict(),
                      marks=None, peaks=OrderedDict())
    return _cache


def years():
    """Every year with a result, newest first."""
    with _lock:
        cache = _fresh()
        if cache["years"] is None:
            with connection() as conn:
                rows = conn.execute(sql.SQL("""
                    SELECT DISTINCT left(date, 4) AS year FROM {} WHERE date ~ '^\\d{{4}}'
                    ORDER BY year DESC""").format(sql.Identifier(DEFAULT_SOURCE_TABLE))).fetchall()
            cache["years"] = [r["year"] for r in rows]
        return cache["years"]


def _cached(period, key, build):
    with _lock:
        cache = _fresh()
        if period.season:
            lists = cache["lists"]
        else:
            lists = cache["ranges"]
            if (period, key) in lists:
                lists.move_to_end((period, key))
        if (period, key) not in lists:
            lists[(period, key)] = build()
            if not period.season and len(lists) > RANGES_CACHED:
                lists.popitem(last=False)
        return lists[(period, key)]


def _rank(out, value):
    """Rank from 1 in the list's order; rows with the same value share the first one's rank."""
    for i, r in enumerate(out):
        r["rank"] = out[i - 1]["rank"] if i and r[value] == out[i - 1][value] else i + 1


def _sprinter(idx, athlete_id, country):
    """Sprinter, Country and Date of Birth for one row."""
    a = idx.by_id.get(athlete_id)
    return {
        "id": athlete_id, "name": a.name if a else None,
        # The athleteId goes beside the name when another athlete has the same one.
        "same_name": idx.same_name(a) > 1 if a else False,
        "country": country, "flag": bool(country) and countries.has_flag(country),
        "country_name": countries.name(country) if country else None,
        "dob": f"{a.dob.month}/{a.dob.day}/{a.dob.year}" if a and a.dob else None,
    }


def _last_countries(conn, period):
    """athleteId -> country of their last race in the period."""
    rows = conn.execute(sql.SQL("""
        SELECT DISTINCT ON ("athleteId") "athleteId" AS id, country FROM {}
        WHERE date BETWEEN %s AND %s AND country IS NOT NULL
        ORDER BY "athleteId", date DESC, _row_id DESC""").format(sql.Identifier(DEFAULT_SOURCE_TABLE)),
        (period.start, period.end)).fetchall()
    return {r["id"]: r["country"] for r in rows}


# ---- best marks -------------------------------------------------------------------------

def bests(period, wind="legal"):
    """Best marks in the period, fastest first; wind is "legal" (wind <= 2.0), "all" or "corrected"."""
    return _cached(period, ("bests", wind), lambda: _build_bests(period, wind))


def _build_bests(period, wind):
    legal = sql.SQL("AND wind <= %(legal)s") if wind == "legal" else sql.SQL("")
    corrected = wind == "corrected"
    # Time-corrected over a season: the row with its fastest time-corrected result, where
    # SeasonBest_Corrected (a running minimum through the season) first reaches its value at the end
    # of the season. Over a date range, that row's time-corrected result.
    best = "SeasonBest_Corrected" if period.season else "time-corrected"
    mark = sql.SQL("{} AS result, 0.0::double precision AS wind").format(sql.Identifier(best)) if corrected \
        else sql.SQL("result, wind")
    order = sql.Identifier("time-corrected" if corrected else "result")
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT DISTINCT ON ("athleteId") "athleteId" AS id, {mark}, country, pos, "Round" AS round, venue,
                   "venueCountry" AS venue_country, date
            FROM {t} WHERE date BETWEEN %(start)s AND %(end)s AND {order} IS NOT NULL
              AND "athleteId" IS NOT NULL {legal}
            ORDER BY "athleteId", {order}, date, _row_id""").format(
            mark=mark, order=order, t=sql.Identifier(DEFAULT_SOURCE_TABLE), legal=legal),
            {"start": period.start, "end": period.end, "legal": LEGAL_WIND}).fetchall()
    idx = athletes.index()
    out = [{
        **_sprinter(idx, r["id"], r["country"]),
        "result": round(r["result"], 2), "wind": r["wind"],
        "place": h2h_network._place(r["pos"]), "round": r["round"],
        "venue": fix_mojibake.repair(r["venue"]), "venue_country": r["venue_country"],
        "venue_country_name": countries.name(r["venue_country"]) if r["venue_country"] else None,
        "venue_flag": bool(r["venue_country"]) and countries.has_flag(r["venue_country"]),
        "date": athletes._us_date(r["date"]), "_date": r["date"],
    } for r in rows]
    # Ties: lower wind first, then the earlier race, then the name.
    out.sort(key=lambda r: (r["result"], r["wind"] if r["wind"] is not None else float("inf"),
                            r["_date"], r["name"] or ""))
    _rank(out, "result")
    for r in out:
        del r["_date"]
    return out


# ---- the world record's progression ---------------------------------------------------------

# The progression starts from Armin Hary's 10.25 (Zürich, 21 June 1960): races before it are left
# out, and from that day on only races at least as fast count.
RECORDS_FROM = ("1960-06-21", 10.25)
# Age records: "senior" is the world record above; the others count only athletes under that age
# on December 31st of the year of the race (its year less their year of birth), the World Athletics
# rule, so a 19-year-old's run in a year they turn 20 is not an under-20 record. Athletes are told
# apart by athleteId, so two of the same name each have their own date of birth. Under 20 starts on
# RECORDS_FROM's day (without its mark, which no junior had run); Under 18 and 16 use every race.
AGE_GROUPS = {"senior": None, "u20": 20, "u18": 18, "u16": 16}
# Area records: "world" counts every athlete; the others only marks run for a country in that
# continent (the row's country column; countries.AREAS).
AREAS = ("world", *countries.AREAS)
# Senior and Under 20 lists, of any area, start on RECORDS_FROM's day; Under 18 and 16 use every
# race. RECORDS_FROM's mark applies to the world senior list only: no junior, and no other area's
# athlete, had run 10.25 by then.
DATED_AGES = ("senior", "u20")
# A mark that would make its athlete younger than this has a wrong date of birth (one of 1991 for a
# race in 1964, say), and is left out of the age records.
YOUNGEST = 12


def records(age="senior", area="world"):
    """The fastest wind-legal mark (wind <= 2.0 m/s, as bests()) as it fell, oldest first, from
    RECORDS_FROM on: every race whose winning mark, to the hundredth, equalled or beat that mark and
    the fastest of every race before it. A race counts once, with its fastest mark (two or more if
    they dead-heated); races on the same day are taken heats, quarterfinals, semifinals then finals.
    Each has the fields of a bests() row but the rank and place, and its date as YYYY-MM-DD ("iso").
    age, a key of AGE_GROUPS, counts only athletes in that age group (with a known date of birth),
    and area, one of AREAS, only marks run for a country of that continent; each race counts with
    its fastest athlete of them."""
    with _lock:
        cache = _fresh()
        if cache["records"] is None:
            cache["records"] = {}
        if (age, area) not in cache["records"]:
            cache["records"][(age, area)] = _build_records(age, area)
        return cache["records"][(age, area)]


def _build_records(age, area):
    idx = athletes.index()
    under = AGE_GROUPS[age]
    from_day = RECORDS_FROM[0] if age in DATED_AGES else None
    from_mark = RECORDS_FROM[1] if age == "senior" and area == "world" else None
    born = []
    filters = []
    if under is not None:
        # Each athlete's year of birth, from the athlete index (their dateOfBirth).
        born = [(a.id, a.dob.year) for a in idx.by_id.values() if a.dob]
        filters.append(sql.SQL("""AND EXISTS (SELECT 1 FROM unnest(%(ids)s::int[], %(born)s::int[]) AS b(id, year)
                                     WHERE b.id = x."athleteId" AND left(x.date, 4)::int - b.year < %(under)s
                                       AND left(x.date, 4)::int - b.year >= %(youngest)s)"""))
    if area != "world":
        filters.append(sql.SQL("AND x.country = ANY(%(codes)s)"))
    ages = sql.SQL(" ").join(filters)
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            WITH r AS (
                SELECT _row_id, "athleteId" AS id, round(result::numeric, 2) AS mark, wind, country, "Round" AS round,
                       venue, "venueCountry" AS venue_country, date, date::date AS day, {rank} AS rr
                FROM {t} x
                WHERE result IS NOT NULL AND wind <= %(legal)s AND "athleteId" IS NOT NULL
                  AND date ~ '^\\d{{4}}-\\d{{1,2}}-\\d{{1,2}}$' {ages}),
            races AS (
                SELECT day, venue, round, min(mark) AS best, min(rr) AS rr, min(_row_id) AS first_row
                FROM r WHERE %(from_day)s::date IS NULL OR day >= %(from_day)s::date GROUP BY day, venue, round
                HAVING %(from_mark)s::numeric IS NULL OR min(mark) <= %(from_mark)s),
            prog AS (
                SELECT *, min(best) OVER (ORDER BY day, rr, first_row
                                          ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before
                FROM races)
            SELECT r.* FROM prog p
            JOIN r ON r.day = p.day AND r.venue IS NOT DISTINCT FROM p.venue
                  AND r.round IS NOT DISTINCT FROM p.round AND r.mark = p.best
            WHERE p.before IS NULL OR p.best <= p.before
            ORDER BY p.day, p.rr, p.first_row, r.wind, r._row_id""").format(
            rank=sql.SQL(athletes.ROUND_RANK), t=sql.Identifier(DEFAULT_SOURCE_TABLE), ages=ages),
            {"legal": LEGAL_WIND, "from_day": from_day, "from_mark": from_mark, "under": under,
             "youngest": YOUNGEST, "ids": [b[0] for b in born], "born": [b[1] for b in born],
             "codes": countries.AREAS.get(area, [])}).fetchall()
    return [{
        **_sprinter(idx, r["id"], r["country"]),
        "result": float(r["mark"]), "wind": r["wind"], "round": r["round"],
        "venue": fix_mojibake.repair(r["venue"]), "venue_country": r["venue_country"],
        "venue_country_name": countries.name(r["venue_country"]) if r["venue_country"] else None,
        "venue_flag": bool(r["venue_country"]) and countries.has_flag(r["venue_country"]),
        "date": athletes._us_date(r["date"]), "iso": r["day"].isoformat(),
    } for r in rows]


# ---- Glicko ratings ------------------------------------------------------------------------

def ratings(period):
    """Glicko ratings at the end of the period, highest first: each athlete's rating_after from their
    last rated race in it, truncated to a tenth ("rating"), as a whole number and tenth ("whole",
    "tenth"), and whether another athlete in the list has the same whole number ("shared"). Raises
    glicko_db.GlickoUnavailable when the ratings are not built."""
    return _cached(period, ("glicko",), lambda: _build_ratings(period))


def _build_ratings(period):
    try:
        with glicko_db.connection() as conn:
            rated = conn.execute("""
                SELECT DISTINCT ON (athlete_id) athlete_id, rating_after FROM rating_history
                WHERE date BETWEEN %s AND %s AND rating_after IS NOT NULL
                ORDER BY athlete_id, id DESC""", (period.start, period.end)).fetchall()
    except psycopg.errors.UndefinedTable:
        raise glicko_db.GlickoUnavailable(glicko_db.GLICKO_DB) from None
    with connection() as conn:
        country = _last_countries(conn, period)
    idx = athletes.index()
    out = []
    for r in rated:
        if not r["athlete_id"].isdigit():
            continue
        athlete_id = int(r["athlete_id"])
        tenths = math.floor(r["rating_after"] * 10)       # truncated, not rounded
        out.append({**_sprinter(idx, athlete_id, country.get(athlete_id)),
                    "rating": tenths / 10, "whole": tenths // 10, "tenth": tenths % 10})
    # Ties (to the tenth) share a rank and are listed by name.
    out.sort(key=lambda r: (-r["rating"], r["name"] or ""))
    _rank(out, "rating")
    # The page shows the whole number, and the tenth only where another athlete has the same whole number.
    per_whole = {}
    for r in out:
        per_whole[r["whole"]] = per_whole.get(r["whole"], 0) + 1
    for r in out:
        r["shared"] = per_whole[r["whole"]] > 1
    return out


# ---- finishing time averages ----------------------------------------------------------------

def averages(period, mode="raw", finals=False):
    """Finishing time averages in the period, fastest first: the mean of each athlete's results
    ("raw") or of their time-corrected results ("corrected"), with the number of races ("races").
    For a season, only athletes with at least FTA_MIN_RACES results. finals=True counts finals only
    (as sub10()'s), for the mean, the minimum and the races alike."""
    return _cached(period, ("fta", mode, finals), lambda: _build_averages(period, mode, finals))


# Finals only: the round letter "f" in pos (features.py's _Finals columns).
_FINALS_ONLY = sql.SQL("AND ({}) = 3").format(sql.SQL(athletes.ROUND_RANK))
# A finishing time average: the mean of the results, each to the hundredth.
_FTA = "avg(round({m}::numeric, 2))::double precision"


def _build_averages(period, mode, finals=False):
    mark = sql.Identifier("time-corrected" if mode == "corrected" else "result")
    only = _FINALS_ONLY if finals else sql.SQL("")
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT "athleteId" AS id, """ + _FTA + """ AS fta, count(*) AS races
            FROM {t} WHERE date BETWEEN %s AND %s AND {m} IS NOT NULL AND "athleteId" IS NOT NULL {only}
            GROUP BY "athleteId" HAVING count(*) >= %s
            """).format(m=mark, only=only, t=sql.Identifier(DEFAULT_SOURCE_TABLE)),
            (period.start, period.end, FTA_MIN_RACES if period.season else 1)).fetchall()
        country = _last_countries(conn, period)
    idx = athletes.index()
    out = [{**_sprinter(idx, r["id"], country.get(r["id"])), "fta": round(r["fta"], 2), "_fta": r["fta"],
            "races": r["races"]} for r in rows]
    # Equal averages (to the hundredth shown) share a rank; the unrounded average, then the name, order them.
    out.sort(key=lambda r: (r["fta"], r["_fta"], r["name"] or ""))
    _rank(out, "fta")
    for r in out:
        del r["_fta"]
    return out


# ---- percentages of sub-10 runs ---------------------------------------------------------------

def sub10(period, mode="raw", finals=False):
    """Percentages of sub-10 runs in the period, highest first, to a tenth ("pct"): raw (wind-legal
    results under 10) or time-corrected. For a season, Sub10Rate-Regular-Seasonal or
    Sub10Rate-Time-Corrected-Seasonal on each athlete's last row of it, by date and import order as
    features.py computes it, for athletes with at least FTA_MIN_RACES results; for a date range, the
    share of their results in it that are sub-10. Equal percentages share a rank and are listed by
    finishing time average ("fta", raw or time-corrected to match), then name.

    finals=True counts finals only (the round letter "f" in pos, as features.py's _Finals columns),
    for the percentage, the minimum, the races and the finishing time average alike: the share of
    the athlete's finals in the period that are sub-10, which is the athlete page's STF%."""
    return _cached(period, ("sub10", mode, finals), lambda: _build_sub10(period, mode, finals))


def _build_sub10(period, mode, finals=False):
    corrected = mode == "corrected"
    if finals:
        flag = "is_sub10_time_corrected" if corrected else "is_sub10_windlegal"
        rate = sql.SQL("avg({}::double precision)").format(sql.Identifier(flag))
        only = _FINALS_ONLY
    elif period.season:
        column = "Sub10Rate-Time-Corrected-Seasonal" if corrected else "Sub10Rate-Regular-Seasonal"
        rate = sql.SQL("(array_agg({} ORDER BY date DESC, _row_id DESC))[1]").format(sql.Identifier(column))
    else:
        flag = "is_sub10_time_corrected" if corrected else "is_sub10_windlegal"
        rate = sql.SQL("avg({}::double precision)").format(sql.Identifier(flag))
    if not finals:
        only = sql.SQL("")
    mark = sql.Identifier("time-corrected" if corrected else "result")
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT "athleteId" AS id, {rate} AS rate,
                   avg(round({m}::numeric, 2))::double precision AS fta, count(*) AS races
            FROM {t} WHERE date BETWEEN %s AND %s AND "athleteId" IS NOT NULL {only}
            GROUP BY "athleteId" HAVING count(*) >= %s
            """).format(rate=rate, m=mark, only=only, t=sql.Identifier(DEFAULT_SOURCE_TABLE)),
            (period.start, period.end, FTA_MIN_RACES if period.season else 1)).fetchall()
        country = _last_countries(conn, period)
    idx = athletes.index()
    out = [{**_sprinter(idx, r["id"], country.get(r["id"])), "pct": round((r["rate"] or 0) * 100, 1),
            "fta": round(r["fta"], 2) if r["fta"] is not None else None, "races": r["races"]} for r in rows]
    out.sort(key=lambda r: (-r["pct"], r["fta"] if r["fta"] is not None else float("inf"), r["name"] or ""))
    _rank(out, "pct")
    return out


# ---- an athlete's peaks --------------------------------------------------------------------------

PEAKS = ("pb", "ffta", "stf")


def peaks(athlete_id):
    """The athlete's peak on three lists: the best rank they ever held on it, and when.

    - "pb": their personal best on bests() (wind-legal) over the date range from the first season's
      January 1st to each day, so a rank holds from the day the mark was run.
    - "ffta" and "stf": their best season's finishing finals time average (averages() of a season,
      finals=True) and percentage of sub-10 final runs (sub10() of a season, finals=True, raw), of
      the seasons up to each season, against every other athlete's best season up to then. A
      season counts only with FTA_MIN_RACES finals or more, as on those lists.

    Values and ranks are those lists': to the hundredth (the percentage to a tenth), equal values
    sharing a rank. Each is None when the athlete has no such value, or {"value", "rank",
    "coranked", "from", "to"}: the best value they held at their best rank and the days (for "ffta"
    and "stf", seasons) it held that rank, up to the day (season) before it was passed or the
    athlete improved on it, or to the end of the last season with results. "coranked" when another
    athlete had the same value at some point in that time. Kept per worker like the lists."""
    seasons = years()
    if not seasons:
        return dict.fromkeys(PEAKS)
    with _lock:
        cache = _fresh()
        if athlete_id in cache["peaks"]:
            cache["peaks"].move_to_end(athlete_id)
            return cache["peaks"][athlete_id]
        if cache["marks"] is None:
            cache["marks"] = _build_marks()
        marks, built = cache["marks"], cache["built"]
    out = {}
    for stat in PEAKS:
        peak = _peak(marks[stat], athlete_id)
        if peak is None:
            out[stat] = None
            continue
        (start, key, rank, tied), following = peak
        if stat == "pb":
            day = date.fromisoformat
            end = day(following) - timedelta(days=1) if following else date(int(seasons[0]), 12, 31)
            when = (athletes.long_date(day(start), sep=""), athletes.long_date(end, sep=""))
        else:
            when = (start, str(int(following) - 1) if following else seasons[0])
        out[stat] = {"value": -key if stat == "stf" else key, "rank": rank, "coranked": tied,
                     "from": when[0], "to": when[1]}
    with _lock:
        cache = _fresh()
        if cache["built"] == built:          # not emptied meanwhile
            cache["peaks"][athlete_id] = out
            if len(cache["peaks"]) > PEAKS_CACHED:
                cache["peaks"].popitem(last=False)
    return out


def _build_marks():
    """Every athlete's improvements on the three peaks() lists, as (when, athleteId, key) in time
    order, a lower key better: for "pb", each day (YYYY-MM-DD) their wind-legal best, to the
    hundredth, improved, as bests() takes it; for "ffta" and "stf", each season their best season's
    finishing finals time average, or percentage of sub-10 final runs (negated), improved, as
    averages() and sub10() take them for a season with finals=True."""
    with connection() as conn:
        pbs = conn.execute(sql.SQL("""
            SELECT id, date, result FROM (
                SELECT "athleteId" AS id, date, result, _row_id,
                       min(result) OVER (PARTITION BY "athleteId" ORDER BY date, _row_id
                                         ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before
                FROM {t} WHERE result IS NOT NULL AND wind <= %s AND "athleteId" IS NOT NULL) r
            WHERE before IS NULL OR result < before
            ORDER BY date, _row_id""").format(t=sql.Identifier(DEFAULT_SOURCE_TABLE)), (LEGAL_WIND,)).fetchall()
        # averages() counts the finals with a result, sub10() every final.
        finals = conn.execute(sql.SQL("""
            SELECT "athleteId" AS id, left(date, 4) AS season, """ + _FTA + """ AS fta, count({m}) AS fta_races,
                   avg(is_sub10_windlegal::double precision) AS rate, count(*) AS races
            FROM {t} WHERE date ~ '^\\d{{4}}' AND "athleteId" IS NOT NULL {only}
            GROUP BY 1, 2 ORDER BY 2""").format(
            m=sql.Identifier("result"), only=_FINALS_ONLY, t=sql.Identifier(DEFAULT_SOURCE_TABLE))).fetchall()
    out = {stat: [] for stat in PEAKS}
    best = {stat: {} for stat in PEAKS}

    def improve(stat, when, athlete_id, key):
        if key < best[stat].get(athlete_id, math.inf):
            best[stat][athlete_id] = key
            out[stat].append((when, athlete_id, key))

    for r in pbs:
        improve("pb", r["date"], r["id"], round(r["result"], 2))
    for r in finals:
        if r["fta_races"] >= FTA_MIN_RACES:
            improve("ffta", r["season"], r["id"], round(r["fta"], 2))
        if r["races"] >= FTA_MIN_RACES:
            improve("stf", r["season"], r["id"], -round((r["rate"] or 0) * 100, 1))
    return out


def _peak(events, athlete_id):
    """The athlete's best rank in events (_build_marks()), going through them in time order:
    ((start, key, rank, tied), the start of the stretch after it or None), for the stretch with their
    best rank, and in it their best key; tied when another athlete had that key in it. None when
    the athlete has no events."""
    current = {}                    # athleteId -> best key so far
    mine = None
    better = equal = 0              # athletes ahead of the athlete's key, and on it
    stretches = []                  # [start, key, rank, tied], each of one key and rank
    for when, group in groupby(events, key=itemgetter(0)):
        for _, other, key in group:
            before = current.get(other, math.inf)
            current[other] = key
            if other == athlete_id:
                mine = key
                better = sum(1 for k in current.values() if k < key)
                equal = sum(1 for a, k in current.items() if k == key and a != athlete_id)
            elif mine is not None:
                if key < mine <= before:
                    better += 1
                if before == mine:
                    equal -= 1
                elif key == mine:
                    equal += 1
        if mine is None:
            continue
        rank = better + 1
        if stretches and stretches[-1][1:3] == [mine, rank]:
            stretches[-1][3] = stretches[-1][3] or equal > 0
        else:
            stretches.append([when, mine, rank, equal > 0])
    if not stretches:
        return None
    i = min(range(len(stretches)), key=lambda i: (stretches[i][2], stretches[i][1]))
    return tuple(stretches[i]), stretches[i + 1][0] if i + 1 < len(stretches) else None