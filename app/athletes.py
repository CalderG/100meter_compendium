"""Athlete search on the home page and each athlete's page, with their results by year.

The index holds every athleteId in the race table, with the name, the country of their most
recent race, date of birth, personal best, season best in their most recent year and active
years, plus their peak and current Glicko rating (from glicko_rankings). It is built and
cached like the Head-to-Head Network's index, and searched with the same ranking
(h2h_network.rank).
"""
import re
import threading
import time
from dataclasses import dataclass
from datetime import date

import psycopg
from psycopg import sql

from . import countries, fix_mojibake, glicko_db, h2h_network
from .db import connection
from .h2h_network import CACHE_SECONDS, LEGAL_WIND, normalize
from .sprinter_h2h import DEFAULT_SOURCE_TABLE

# The current rating is shown only while the athlete's last race is at most this many months old;
# after that just the peak rating is.
CURRENT_RATING_MONTHS = 18


@dataclass
class Athlete:
    id: int
    name: str
    norm: str
    tokens: tuple
    country: str | None          # code from the athlete's most recent race
    dob: date | None
    pb: float | None             # best wind-legal result
    pb_year: str | None
    best: float | None           # best result at any wind, shown when there is no legal one
    best_year: str | None
    sb: float | None             # best wind-legal result in last_year
    sb_any: float | None         # best result at any wind in last_year
    first_year: str | None
    last_year: str | None
    last_date: str | None        # date of the most recent race
    peak: float | None           # highest rating_after in rating_history
    rating: float | None         # athlete_ratings.rating, after their most recent race

    def summary(self, same_name=1):
        return {
            "id": self.id, "name": self.name, "country": self.country,
            "pb": self.pb, "pb_year": self.pb_year,
            "best": self.best if self.pb is None else None, "best_year": self.best_year if self.pb is None else None,
            "first_year": self.first_year, "last_year": self.last_year,
            "peak": self.peak, "same_name": same_name,
        }


def _parse_dob(text):
    """dateOfBirth is M/D/YYYY, or YYYY-MM-DD in a few rows."""
    m = re.fullmatch(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*", text or "")
    parts = (int(m.group(3)), int(m.group(1)), int(m.group(2))) if m else None
    if parts is None:
        m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*", text or "")
        parts = tuple(int(g) for g in m.groups()) if m else None
    try:
        return date(*parts) if parts else None
    except ValueError:
        return None


def _current_ratings():
    """athlete_id (text) -> rating after their most recent race; empty when the ratings are not built."""
    try:
        with glicko_db.connection() as conn:
            rows = conn.execute("SELECT athlete_id, rating FROM athlete_ratings").fetchall()
    except (glicko_db.GlickoUnavailable, psycopg.errors.UndefinedTable):
        return {}
    return {r["athlete_id"]: r["rating"] for r in rows}


def _build(conn, peaks, ratings):
    rows = conn.execute(sql.SQL("""
        WITH r AS (
            SELECT "athleteId" AS id, name, country, "dateOfBirth" AS dob, result, wind, date, _row_id,
                   max(left(date, 4)) OVER (PARTITION BY "athleteId") AS last_year
            FROM {} WHERE "athleteId" IS NOT NULL
        )
        SELECT id, mode() WITHIN GROUP (ORDER BY name) AS name,
               (array_agg(country ORDER BY date DESC, _row_id DESC) FILTER (WHERE country IS NOT NULL))[1] AS country,
               (array_agg(dob ORDER BY date DESC, _row_id DESC) FILTER (WHERE dob IS NOT NULL))[1] AS dob,
               min(result) FILTER (WHERE wind <= %(legal)s) AS pb,
               (array_agg(left(date, 4) ORDER BY result, date) FILTER (WHERE wind <= %(legal)s))[1] AS pb_year,
               min(result) AS best,
               (array_agg(left(date, 4) ORDER BY result, date))[1] AS best_year,
               min(result) FILTER (WHERE left(date, 4) = last_year AND wind <= %(legal)s) AS sb,
               min(result) FILTER (WHERE left(date, 4) = last_year) AS sb_any,
               left(min(date), 4) AS first_year, last_year, max(date) AS last_date
        FROM r GROUP BY id, last_year""").format(sql.Identifier(DEFAULT_SOURCE_TABLE)),
        {"legal": LEGAL_WIND}).fetchall()
    athletes = []
    for r in rows:
        norm = normalize(r["name"])
        peak, rating = peaks.get(str(r["id"])), ratings.get(str(r["id"]))
        athletes.append(Athlete(
            id=r["id"], name=r["name"], norm=norm, tokens=tuple(norm.split()), country=r["country"],
            dob=_parse_dob(r["dob"]), pb=_mark(r["pb"]), pb_year=r["pb_year"],
            best=_mark(r["best"]), best_year=r["best_year"], sb=_mark(r["sb"]), sb_any=_mark(r["sb_any"]),
            first_year=r["first_year"], last_year=r["last_year"], last_date=r["last_date"],
            peak=round(peak, 1) if peak is not None else None,
            rating=round(rating, 1) if rating is not None else None,
        ))
    return h2h_network.Index(athletes)


def _mark(value):
    return round(value, 2) if value is not None else None


_cache = {"key": None, "built": 0.0, "index": None}
_lock = threading.Lock()


def index():
    """This worker's athlete index, rebuilt when the race table is reloaded or the Glicko ratings rebuilt."""
    with _lock:
        key, now = h2h_network._versions(), time.monotonic()
        if _cache["index"] is not None and _cache["key"] == key and now - _cache["built"] < CACHE_SECONDS:
            return _cache["index"]
        peaks, ratings = h2h_network._glicko_peaks(), _current_ratings()
        with connection() as conn:
            built = _build(conn, peaks, ratings)
        _cache.update(key=key, built=now, index=built)
        return built


def search(query, limit=h2h_network.SUGGESTION_LIMIT):
    """Name suggestions, ranked as the Head-to-Head Network's; ties go to the more recently active."""
    return h2h_network.rank(index(), query, limit, tiebreak=lambda a: -int(a.last_year or 0))


def _months_before(day, months):
    y, m = divmod(day.year * 12 + day.month - 1 - months, 12)
    m += 1
    for d in (day.day, 30, 29, 28):     # the same day of the month, or that month's last day
        try:
            return date(y, m, d)
        except ValueError:
            continue


def long_date(day, sep=","):
    """August 21st, 1986 (with sep="", August 21st 1986)."""
    suffix = "th" if 11 <= day.day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return f"{day:%B} {day.day}{suffix}{sep} {day.year}"


def _age(dob, today):
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def profile(athlete_id, today=None):
    """What the athlete's page shows, or None for an unknown athleteId."""
    a = index().by_id.get(athlete_id)
    if a is None:
        return None
    today = today or date.today()
    cutoff = _months_before(today, CURRENT_RATING_MONTHS).isoformat()
    recent = a.last_date is not None and a.last_date >= cutoff
    return {
        "athlete": a,
        "country_name": countries.name(a.country) if a.country else None,
        "flag": a.country if a.country and countries.has_flag(a.country) else None,
        "dob": long_date(a.dob) if a.dob else None,
        "age": _age(a.dob, today) if a.dob else None,
        # The current rating only while the last race is within CURRENT_RATING_MONTHS.
        "rating": a.rating if recent else None,
        "recent": recent,
    }


# Same-day races run heats, quarterfinals, semifinals, finals: features.py's ROUND_ORDER on the
# round letter in pos, unknown last.
ROUND_RANK = """CASE lower(substring(pos FROM '\\d+([a-zA-Z])'))
                WHEN 'h' THEN 0 WHEN 'q' THEN 1 WHEN 's' THEN 2 WHEN 'f' THEN 3 ELSE 9 END"""


def results_by_year(athlete_id):
    """The athlete's results, one entry per year, newest year first: (year, {"summary", "rows"}).
    Rows run newest first, each with its result and time-corrected result. In the summary, AFP and
    FTA are the means of the year's places and results as the table shows them (FTA's "_tc", of its
    time-corrected results); ST%, PB and SB, raw and time-corrected ("_tc"), and AMP and HMP (the
    away and home median places), come from the year's last row by date and import order, the order
    features.py computes them in. STF% ("stf", "stf_tc") and FFTA ("ffta", "ffta_tc") are ST% and FTA over the year's
    finals only."""
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT left(date, 4) AS year, date, venue, "venueCountry" AS country, "Round" AS round,
                   result, wind, pos, competition,
                   "Sub10Rate-Regular-Seasonal" AS st, "PersonalBest" AS pb, "SeasonBest" AS sb,
                   "time-corrected" AS result_tc, "Sub10Rate-Time-Corrected-Seasonal" AS st_tc,
                   "PersonalBest_Corrected" AS pb_tc, "SeasonBest_Corrected" AS sb_tc,
                   "AwayMedianPlacement" AS amp, "HomeMedianPlacement" AS hmp,
                   is_sub10_windlegal AS s10, is_sub10_time_corrected AS s10c,
                   {rank} AS round_rank, _row_id
            FROM {t} WHERE "athleteId" = %s AND date ~ '^\\d{{4}}'""").format(
            rank=sql.SQL(ROUND_RANK), t=sql.Identifier(DEFAULT_SOURCE_TABLE)), (athlete_id,)).fetchall()
    by_year = {}
    for r in rows:
        by_year.setdefault(r["year"], []).append(r)
    out = []
    for year in sorted(by_year, reverse=True):
        rows = by_year[year]
        last = max(rows, key=lambda r: (r["date"], r["_row_id"]))
        summary = {k: last[k] for k in ("st", "pb", "sb", "st_tc", "pb_tc", "sb_tc", "amp", "hmp")}
        # STF%: ST% over the year's finals only (round_rank 3, as features.py's _Finals columns).
        finals = [r for r in rows if r["round_rank"] == 3]
        summary.update(stf=_mean(r["s10"] for r in finals), stf_tc=_mean(r["s10c"] for r in finals))
        rows.sort(key=lambda r: (r["date"], r["round_rank"], r["_row_id"]), reverse=True)
        shown = [{
            "date": _us_date(r["date"]), "venue": fix_mojibake.repair(r["venue"]), "country": r["country"],
            "flag": countries.has_flag(r["country"]),
            "country_name": countries.name(r["country"]) if r["country"] else None,
            "round": r["round"], "result": _mark(r["result"]), "result_tc": _mark(r["result_tc"]),
            "wind": r["wind"], "place": h2h_network._place(r["pos"]), "competition": r["competition"],
        } for r in rows]
        summary.update(afp=_mean(r["place"] for r in shown), fta=_mean(r["result"] for r in shown),
                       fta_tc=_mean(r["result_tc"] for r in shown),
                       # FFTA: FTA over the year's finals only, the marks as the table shows them.
                       ffta=_mean(_mark(r["result"]) for r in finals),
                       ffta_tc=_mean(_mark(r["result_tc"]) for r in finals))
        out.append((year, {"summary": summary, "rows": shown}))
    return out


# Championships: (heading, kind, {competition: its name}), in the order shown. Olympic Games and
# World Championships give medals (static/medals/: gold, silver, bronze); National Championships,
# which take in Olympic Trials too, the rosettes (static/ribbons/: blue, red, white).
CHAMPIONSHIPS = (
    ("Olympic Games", "medal", {"OG": "Olympic Games"}),
    ("World Championships", "medal", {"WC": "World Championships"}),
    ("National Championships", "ribbon", {"NC": "National Championships", "OT": "Olympic Trials"}),
)
PRIZES = {"medal": ("gold", "silver", "bronze"), "ribbon": ("blue", "red", "white")}
PRIZE_CODES = [code for _, _, codes in CHAMPIONSHIPS for code in codes]

_finals_cache = {"key": None, "built": 0.0, "main": None}
_finals_lock = threading.Lock()


def _meet(competition_id, venue, day):
    """A meet: its competitionId, or where and when it was when that is missing."""
    return ("id", competition_id) if competition_id is not None else ("at", venue, day)


def main_finals():
    """{meet: (date, Round)}: the main final of every meet with an OG, WC, NC or OT row. A meet can
    number several finals (B finals, junior or para races), and the main one is not always "Final 1"
    (Jamaica's 2024 championships ran it as "Final 3"), so it is the final, across all the meet's
    days, with the fastest result in it; then the one with more runners. Cached like the index."""
    with _finals_lock:
        key, now = h2h_network._versions(), time.monotonic()
        if _finals_cache["main"] is not None and _finals_cache["key"] == key and now - _finals_cache["built"] < CACHE_SECONDS:
            return _finals_cache["main"]
        with connection() as conn:
            rows = conn.execute(sql.SQL("""
                SELECT DISTINCT ON (cid, at_venue, at_day) cid, at_venue, at_day, date, round
                FROM (SELECT "competitionId" AS cid,
                             CASE WHEN "competitionId" IS NULL THEN venue END AS at_venue,
                             CASE WHEN "competitionId" IS NULL THEN date END AS at_day,
                             date, "Round" AS round, min(result) AS best, count(*) AS runners
                      FROM {t}
                      WHERE "Round" ~ '^Final'
                        AND ("competitionId" IN (SELECT "competitionId" FROM {t} WHERE competition = ANY(%s))
                             OR ("competitionId" IS NULL AND competition = ANY(%s)))
                      GROUP BY 1, 2, 3, 4, 5) finals
                ORDER BY cid, at_venue, at_day, best NULLS LAST, runners DESC, round""").format(
                t=sql.Identifier(DEFAULT_SOURCE_TABLE)), (PRIZE_CODES, PRIZE_CODES)).fetchall()
        main = {_meet(r["cid"], r["at_venue"], r["at_day"]): (r["date"], r["round"]) for r in rows}
        _finals_cache.update(key=key, built=now, main=main)
        return main


def medals(athlete_id):
    """The athlete's medals and rosettes: each main final (main_finals()) of an Olympic Games ("OG"),
    World Championships ("WC"), National Championships ("NC") or Olympic Trials ("OT", with the
    National Championships) they finished first, second or third in, by part, oldest first. Each
    has the prize, the place, the competition's name, the yearOfResult, the venue's country (the
    nation whose championships or trials they were) and the race's result, wind, venue and date."""
    part_of = {code: i for i, (_, _, codes) in enumerate(CHAMPIONSHIPS) for code in codes}
    main = main_finals()
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT competition, "competitionId" AS cid, "Round" AS round, "yearOfResult" AS year, pos, result,
                   wind, venue, "venueCountry" AS country, date, _row_id
            FROM {t} WHERE "athleteId" = %s AND competition = ANY(%s) AND "Round" ~ '^Final'""").format(
            t=sql.Identifier(DEFAULT_SOURCE_TABLE)), (athlete_id, PRIZE_CODES)).fetchall()
    out = [[] for _ in CHAMPIONSHIPS]
    for r in sorted(rows, key=lambda r: (r["date"], r["_row_id"])):
        if main.get(_meet(r["cid"], r["venue"], r["date"])) != (r["date"], r["round"]):
            continue
        place = h2h_network._place(r["pos"])
        if place in (1, 2, 3):
            i = part_of[r["competition"]]
            _, kind, codes = CHAMPIONSHIPS[i]
            out[i].append({
                "prize": PRIZES[kind][place - 1], "place": place, "competition": codes[r["competition"]],
                "year": r["year"], "country": r["country"],
                "country_name": countries.name(r["country"]) if r["country"] else None,
                "result": _mark(r["result"]), "wind": r["wind"], "venue": fix_mojibake.repair(r["venue"]),
                "date": long_date(date.fromisoformat(r["date"][:10])),
            })
    return [(heading, kind, out[i]) for i, (heading, kind, _) in enumerate(CHAMPIONSHIPS)]


def _mean(values):
    """The mean of the values that are not None, or None when there are none."""
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _us_date(text):
    """YYYY-MM-DD as M/D/YYYY, the form dateOfBirth uses; anything else unchanged."""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text or "")
    return f"{int(m.group(2))}/{int(m.group(3))}/{m.group(1)}" if m else text


def ratings(athlete_id):
    """The athlete's Glicko rating after each race, oldest first, with the race's venue and country,
    round, result and place. The race comes from the race table, matched on venue, date and round
    (glicko_rankings.results leaves result, pos and venueCountry empty); with two rows for one race,
    the better place, then result, as sprinter_h2h picks. An empty list when they have no rating.
    Raises glicko_db.GlickoUnavailable when the ratings are not built."""
    try:
        with glicko_db.connection() as conn:
            history = conn.execute("""
                SELECT date, venue, round, rating_before, rating_after FROM rating_history
                WHERE athlete_id = %s ORDER BY id""", (str(athlete_id),)).fetchall()
    except psycopg.errors.UndefinedTable:
        raise glicko_db.GlickoUnavailable(glicko_db.GLICKO_DB) from None
    with connection() as conn:
        rows = conn.execute(sql.SQL("""
            SELECT venue, date, "Round" AS round, result, pos, "venueCountry" AS country
            FROM {} WHERE "athleteId" = %s""").format(sql.Identifier(DEFAULT_SOURCE_TABLE)), (athlete_id,)).fetchall()
    races = {}
    for r in sorted(rows, key=lambda r: (h2h_network._place(r["pos"]) or 999, r["result"] or 999)):
        races.setdefault((r["venue"], r["date"], r["round"]), r)
    out = []
    for h in history:
        race = races.get((h["venue"], h["date"], h["round"]), {})
        country = race.get("country")
        out.append({
            "date": h["date"], "venue": fix_mojibake.repair(h["venue"]),
            "country": country, "country_name": countries.name(country) if country else None,
            "round": h["round"], "result": _mark(race.get("result")), "place": h2h_network._place(race.get("pos")),
            "rating_before": h["rating_before"], "rating_after": h["rating_after"],
        })
    return out


def best_progression(results):
    """Year, personal best and season best at the end of each year, oldest first, from
    results_by_year(): the year's PersonalBest and SeasonBest (wind-legal, so None until there is one)."""
    return [{"year": y, "pb": r["summary"]["pb"], "sb": r["summary"]["sb"]} for y, r in reversed(results)]
