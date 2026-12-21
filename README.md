# Sprint Data CRUD app

A Flask web app and JSON API for creating, reading, updating and deleting rows from the parquet files in this folder. The data is stored in PostgreSQL, and everything runs in Docker.

**The data is not in this repository.** The parquet files, database dumps, backups and model posteriors are kept privately; `.gitignore` keeps them out. To run the site, put your own parquet files in this folder (see the table below for the names it expects) before starting it. Without them the site starts with an empty database.

## Run it

```sh
cp .env.example .env    # then set real passwords and a secret key in .env
docker compose up -d --build
```

Then open http://localhost:5000.

The first time it starts, the `web` container imports every `*.parquet` file in this folder into PostgreSQL, which takes about 10 seconds. After that, your edits live in the database (the `pgdata` volume). The parquet files are mounted read-only and are never changed.

| Parquet file | Table | Primary key |
|---|---|---|
| `glicko_ratings_history.parquet` | `glicko_ratings_history` | `id` (from the file) |
| `rankingData_v14.parquet` | `rankingdata_v14` | `_row_id` (added, because the file has no unique key) |

A new parquet file dropped into this folder is imported on the next `docker compose restart web`.

### Useful commands

```sh
# Re-import all parquet files, discarding edits made in the database
docker compose exec web flask load-data --force

# psql shell
docker compose exec db psql -U sprint

# Stop (keeps data) / stop and delete the database
docker compose down
docker compose down -v
```

Settings come from environment variables or a `.env` file (copy `.env.example`): `POSTGRES_PASSWORD`, `SECRET_KEY` and `GLICKO_READER_PASSWORD` are required and have no defaults; `POSTGRES_USER`, `POSTGRES_DB` and `WEB_PORT` are optional. Never commit `.env`.

## Web UI

The site is called **The 100m Compendium** (top bar and page titles). In the top bar, the **Leaderboards** button has `leaderboard_icon.svg` after its name, and the Head-to-Head Network button shows `heads_icon.svg` (inverted to white, alt text "Head-to-Head") in place of "Head-to-Head", then "Network"; both are in `app/static/icons`.

- **Home** (`/`): the athlete search (see [Athlete search and athlete pages](#athlete-search-and-athlete-pages)). The datasets and the Glicko ratings are reached only from the **Datasets** and **Glicko ratings** links in the top bar. The whole top bar on every page (the name, at 32px, the page after its "/", and the links) and the placeholders of the home page's and the Head-to-Head Network's search boxes are set in Sangyo Italic (GGBotNet, SIL Open Font License 1.1) from the `font` folder, which the Dockerfile copies into `static/font` (`@font-face` in `static/style.css`); everything else, what is typed in the search box and its suggestions included, keeps the system font.
- **Placement Prediction Model** (`/models`, the first button in the top bar, with a red capital upsilon after its name): LightGBM v3 w/ peaking's test results and code (see [Placement Prediction Model](#placement-prediction-model)).
- **Datasets** (`/datasets`): a list of the imported tables with row counts.
- **Leaderboards** (`/leaderboards`, the button in the top bar): every athlete's season best, Glicko rating, finishing time average or percentage of sub-10 runs in one season (see [Leaderboards](#leaderboards)).
- **Table view**: pages through the rows, sorts by clicking a column header, searches across all text columns, and filters by any column (`=, ≠, <, ≤, >, ≥, contains, is empty, is not empty`).
- **New row / Edit / Delete**: blank form fields are stored as NULL. If you leave the key blank on a new row, the next number is assigned automatically.
- **Download parquet**: exports the table's current contents as a parquet file with the original columns and types. The derived columns are left out (the app works them out again on import), so for `rankingdata` the file holds the 16 base columns plus `Temp` (°C), `Humidity` (%) and `SurfacePressureKPA` (kPa).

## JSON API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/tables` | List the tables, with columns, key and row count |
| GET | `/api/tables/<table>` | Describe one table |
| GET | `/api/tables/<table>/rows` | List rows (see query parameters below) |
| POST | `/api/tables/<table>/rows` | Create a row, returns `201` with a `Location` header |
| GET | `/api/tables/<table>/rows/<pk>` | Read one row |
| PATCH | `/api/tables/<table>/rows/<pk>` | Update only the columns you send |
| PUT | `/api/tables/<table>/rows/<pk>` | Replace the row; columns you leave out become NULL |
| DELETE | `/api/tables/<table>/rows/<pk>` | Delete a row, returns `204` |
| GET | `/api/tables/<table>/export` | Download the table as parquet |

Query parameters for listing rows:

- `limit` (default 50, max 1000) and `offset`
- `sort=<column>` and `order=asc|desc`
- `search=<text>`: case-insensitive match against every text column
- `<column>=<value>`: equals. Add a suffix for other comparisons: `__ne`, `__lt`, `__lte`, `__gt`, `__gte`, `__contains`, `__isnull=true|false`

```sh
curl "localhost:5000/api/tables/glicko_ratings_history/rows?name__contains=bolt&sort=rating_after&order=desc&limit=5"
curl "localhost:5000/api/tables/rankingdata_v14/rows?result__lt=9.8&wind__lte=2&sort=result"

curl -X POST localhost:5000/api/tables/glicko_ratings_history/rows \
     -H "Content-Type: application/json" -d '{"athlete_id": "999", "name": "Test Runner", "time_corrected": 9.99}'
curl -X PATCH localhost:5000/api/tables/glicko_ratings_history/rows/381934 \
     -H "Content-Type: application/json" -d '{"venue": "Paris"}'
curl -X DELETE localhost:5000/api/tables/glicko_ratings_history/rows/381934
```

Errors come back as `{"error": "..."}` with status 400 (bad column or value), 404 (no such table or row) or 409 (duplicate key).

## Derived columns (rankingData_static_reranked.parquet, rankingData_static_reranked_wikiRounds.parquet)

`rankingData_static_reranked.parquet` and `rankingData_static_reranked_wikiRounds.parquet` hold the base columns; both get the derived columns below. `rankingData_static_reranked_wikiRounds.parquet` loads into the table `rankingdata` (`TABLE_NAMES` in `app/schema.py`), and it also carries a copy of the five `*_Finals` columns; on import, the app ignores any derived column in a file and works it out again. When the app imports it into `rankingdata_static_reranked`, it adds 30 derived columns in SQL: 22 use the same names as `rankingData_v14.parquet`, plus `LastRaceDays`, `AwayMedianPlacement`, `HomeMedianPlacement` and the five `*_Finals` columns (see `app/features.py`). These columns are read-only in the UI and API. Other parquet files are imported unchanged.

- **`GENERATED ALWAYS AS ... STORED`** (values from the same row only): `yearOfBirth`, `time-corrected` (Mureika's wind/altitude correction from `sprintFeatureBuilding.py`), `yearOfResult`, `monthOfResult`, `dayOfResult`, `ageDuringResult` (days / 365), `is_sub10_windlegal` (result < 10 and wind ≤ 2.0), `is_sub10_time_corrected`.
- **Kept current by triggers**: PostgreSQL doesn't allow generated columns to read other rows, so these are ordinary columns. After any insert, update or delete, statement-level triggers recompute every row for each athlete affected.
  - `PersonalBest` and `SeasonBest` are running bests over wind-legal marks only. `*_Corrected` versions are the running bests of `time-corrected`.
  - `PreviousPlacement`, `PreviousResult` and `PreviousTime-Corrected` come from the athlete's previous race.
  - `LastRaceDays` is the number of days between the race and the athlete's previous race in the same season (date, then round, then file order, as the `Previous*` columns), so 0 for a second race on the same day. It is empty for the first race of each season, which restarts each year like `SeasonBest`.
  - `PerformanceMovingAverage*` is the mean of the previous ≤3 marks, restarting each season.
  - `Sub10Rate-*` is the running share of sub-10 marks (`-Seasonal` restarts each year).
  - `PlacementAverage` is the mean of `PreviousPlacement` over the current race and the athlete's 2 races before it, across dates (date, then file order). This is rankingData_v17's definition: `groupby("athleteId")["PreviousPlacement"].rolling(3, min_periods=1).mean()` on rows sorted by athlete, date and file order.
  - `AwayMedianPlacement` and `HomeMedianPlacement` are the median place (the first number in `pos`) of the athlete's away and home races so far in the season, up to and including the current race, restarting each year like `SeasonBest`. A race is at home when its `venueCountry` equals the row's `country`, and away when they differ; with either missing it counts as neither. With an even number of races the median is the mean of the middle two (e.g. 2.5). The value is empty until the athlete has had an away (or home) race that season. On the season's last row it is the median for the whole season.
  - The `*_Finals` columns are their namesakes counting finals only (`Round` starting "Final", so "Final 2" too, which matches the `f` in `pos` on every row). Every row gets them, a heat included, from the athlete's finals up to it, and they're empty until there is one:
    - `PerformanceMovingAverage_Finals` and `PerformanceMovingAverage_Finals_Time-Corrected`: the mean time (or `time-corrected`) of the athlete's last ≤3 finals before the race, restarting each season.
    - `PlacementAverage_Finals`: the mean place of the athlete's last ≤3 finals before the race, across seasons.
    - `AwayMedianPlacement_Finals` and `HomeMedianPlacement_Finals`: the median place of the athlete's away and home finals so far in the season, up to and including the current race if it's a final, so they aren't "before the race" values.

A table loaded before a trigger-kept column was added to `features.py` gets it at the next start: `flask load-data` adds the missing columns, replaces the refresh function and fills every row (about 10 s for the whole table), without reloading the parquet file.

Race order is by date, with same-day races in file order. The previous-race columns and moving averages also put heats before quarterfinals, semifinals and finals, using the round letter in `pos` (h < q < s < f, anything else last), matching how v14 was built.

Check accuracy against a reference file's stored values with:

```sh
docker compose exec web flask compare-features --reference rankingdata_v17 --pair-via rankingdata_v16
```

Options: `--reference` sets the table to compare against (default `rankingdata_v14`). Rows pair by original position: `_row_id` for files in the original order, or `__index_level_0__` for a file saved with its pandas index (v15, v16). Use `--pair-via` for a file in the same row order as one that has that index (v17 is v16 with its index reset). `--samples N` shows N mismatching rows per column, and `--csv PATH` (with `--exclude COLUMN`) writes every mismatching row.

## Glicko ratings (glicko_rankings database)

`app/dbBuilder.py` builds Glicko ratings from `rankingdata` (imported from `rankingData_static_reranked_wikiRounds.parquet`, with the same derived columns as `rankingdata_static_reranked`) into a separate PostgreSQL database, `glicko_rankings`, on the same server. That database is stored in the same `pgdata` volume. The rating maths is unchanged, in `rankingSystem.py`, `novelty.py` and `fix_mojibake.py`; the tables are defined in `schema_by_id.sql`.

```sh
docker compose exec web flask build-glicko              # --option NAME, --limit N, --source-table NAME
docker compose exec db psql -U sprint -d glicko_rankings
```

Each run is a full rebuild in one transaction: `results`, `athlete_ratings` and `rating_history` are emptied and refilled. Ratings don't update automatically, so rerun it after editing `rankingdata`.

### On the site

- **Browse:** **Glicko ratings** in the top bar (`/glicko`) lists the three tables. Each opens in the same search, filter, sort and paging grid as the datasets, read-only.
- **SQL query:** `/glicko/query` runs one read-only `SELECT` (or `WITH … SELECT`), with example queries, a row limit of up to 5,000 and CSV download. Query URLs can be bookmarked and shared.
- **API:**

  | Method | Path | Purpose |
  |---|---|---|
  | GET | `/api/glicko/tables` | Tables, columns and row counts |
  | GET | `/api/glicko/tables/<table>/rows` | Rows, with the same filter, `search`, `sort`, `order`, `limit` and `offset` parameters as `/api/tables/...` |
  | GET | `/api/glicko/tables/<table>/rows/<pk>` | One row |
  | GET/POST | `/api/glicko/query` | `sql`, `limit`, `format=json` or `csv` (POST takes a JSON body) |

  These return `503` until `flask build-glicko` has been run.

**Login used by the SQL page:** queries run as `glicko_reader`, not the app's superuser login. That login can only connect to `glicko_rankings` and `SELECT` from its tables. Each query is a single statement in a read-only transaction, with a 15-second timeout. `flask glicko-reader` creates or refreshes it; it runs automatically on startup and after `flask build-glicko`. Set its password with `GLICKO_READER_PASSWORD`.

## Head-to-head records (sprinter_h2h.py)

`app/sprinter_h2h.py` builds two tables in the sprint database from `rankingdata`. Both are listed on the Datasets page.

- `raw_h2h_results`: one row per athlete per opponent per race, with `winner` set to the athlete's name, the opponent's name, or `Draw`.
- `cumulative_h2h_records`: each athlete's `wins`, `losses` and `draws` against each opponent, with `rate` = wins / (wins + losses + draws) and `win_loss_difference` = wins − losses. `final_wins`, `final_losses`, `final_draws`, `final_rate` and `final_win_loss_difference` are the same counted over finals only (any `Round` starting with "Final", so "Final 2" B finals count too); `final_rate` is NULL for a pair who never met in a final.

A race is venue + date + Round + competitionId. Order is the first integer in `pos`, then `result`. Same `pos` and same `result` is a draw. Opponents are matched by `athleteId`. When both athletes share a name, `opponent_name` is `Name (opponent athleteId)`.

```sh
docker compose exec web python -m app.sprinter_h2h      # --source-table NAME
```

Each run drops and rebuilds both tables in one transaction. Rerun it after editing `rankingdata`.

### Head-to-Head Network page

The **Head-to-Head Network** button in the top bar opens `/head-to-head` (the old address, `/h2h-network/background-revamp`, redirects there). `/images/<file>` serves the images folder with the right media type.

- **Search**: suggestions appear while typing. They ignore case, accents and word order, and offer "Did you mean" names for typos. Each suggestion shows personal best (best result with wind ≤ +2.0, or the best wind-aided mark as `w` when there is none), active years, opponents and peak rating. When several athletes share a name, they are grouped under a heading, and pressing Enter asks you to pick one instead of guessing. No two athletes sharing a name have the same PB, years, opponent count and peak, so athleteId is not shown.
- **Network**: the chosen athlete's star has one star per opponent in `cumulative_h2h_records` around it. Opponents spiral outward roughly in order of how often they met, each nudged off the spiral, and the constellation bulges toward one side so the athlete is off its middle. Stars are then pushed apart until the outlines of any two (measured to their outermost tips) are at least 200 world units apart (`GAP`), and at least 260 from the athlete's star (`CENTER_GAP`). The layout is seeded by athleteId, so it is the same on every visit.
- **Stars**: each star is a star-shaped outline: 4 to 11 points, with the notches at one of three depths (the template's spikiest shapes leave too little room for a name). An athlete always gets the same shape, picked from their athleteId, and the name fits inside it. The colour comes from the peak Glicko rating (highest `rating_after` in `rating_history`): yellow from 2000 (these stars are also larger), blue from 1600, white below 1600 or with no rating (`BIG_PEAK` and `BLUE_PEAK` in `static/h2h_network.js`). The halo is two slightly larger copies of the outline (1.4× and 1.12×) that fade out toward their tips.
- **Arrows**: the stars are not joined until you click one; then only that opponent's arrow is drawn, and it goes when the record box closes. The arrow points at whoever leads the head-to-head: green from the opponent to the athlete when `win_loss_difference` is positive, red from the athlete to the opponent when it is negative. A level record is a grey line with no arrowhead. Thickness grows with the size of the difference, the difference is printed beside the arrow (its size follows the zoom more gently than the stars do, staying between 13 and 30 px on screen: `LABEL_PX`, `LABEL_MIN_PX`, `LABEL_MAX_PX` in h2h_network.js), and the clicked star is outlined in the arrow's colour.
- **Using it**: click an opponent's star (or Tab to it and press Enter) to see the centre athlete's wins, losses, draws and win rate against them. The box sits beside the opponent's star, preferably on the side facing away from the athlete, and never covers either star, the arrow, its number or the toolbar; if the arrow runs off screen or there is no clear spot, the view slides over 0.75 s (`SLIDE_MS`), pulling back if needed but never in, to fit them. Dragging the view for 2 seconds with the box open closes it, and so does **Recenter**. The expand button at the top right of the athlete's window (`images/expand_icon.png`, shown white, pointing up while open) folds the window down to just **New search**, **Recenter** and itself; pressed again, it opens the window with the athlete's details, legend and opponent search as before. The window opens unfolded after each **New search**, and a record's box is placed clear of the window at whichever size it is. Once the view has flown in to an athlete, and again after **Recenter**, their star gives a short shine (a flash, a ring leaving its tips and a four-pointed glint) lasting 20 frames at 60 a second (`SHINE_FRAMES`), so it is clear which star is theirs. The box has a **Show more** button that switches to a table of every race the two ran together, newest first: date, venue, round, each athlete's result and place, the winner (either athlete, or Draw) and the centre athlete's win rate against the opponent after that race: green when the race raised it, red when it lowered it, grey when it was unchanged (and for the first race). Above the table, wins and the win rate are green, losses red, and the net green above 0, red below and grey at 0. **Finals Only** shows just their finals, with the summary and the Win Rate column counted over finals only (from the `final_` columns); the button then reads **All Results** and switches back. Each table opens on all results. Races on the same day go heats, quarterfinals, semifinals, finals. The table fades in, and **Return to the H2H Network** (top left) fades it out back to the network as it was left; the table has its own URL (`?athlete=<id>&vs=<opponent id>`), so Back and Forward move between the two. The box also has a **Center on …** button that dives into that star and shows the opponent's own network. Zoom with the scroll wheel, a pinch, the + and − buttons in the bottom right, or the + and − keys; drag to move. The URL (`?athlete=<id>`) can be bookmarked, and Back returns to the previous athlete or the search.
- **Opponent search**: under the athlete's details (PB, active years, peak rating), a box with a search button finds one of their opponents by name. Choosing one draws that opponent's arrow and opens the record, as clicking their star does, and the box empties.
- **Field**: a field of stars on plain black, one for every athleteId in `rankingdata` (34,697). Each has a star-shaped outline (4 to 11 points, at four notch depths) and the colour of the athlete's star in a network: yellow for a peak rating from 2000, blue from 1600, white otherwise. Places, sizes, brightness and shapes are seeded by athleteId, about 30% of the stars gather in a band like the Milky Way, and the field repeats in every direction so it never runs out. On a desktop screen the whole field fits behind the search; on a smaller one the search shows part of it. It is drawn with WebGL (`static/h2h_field.js`), one point per star, so the flight stays smooth with every star in view; without WebGL it is drawn on a 2D canvas, more slowly.
- **Flight**: choosing an athlete (or opening a link to one) flies the view through the field to that athlete's own star, so the star zoomed in on has the colour of their rating range. Neighbouring stars spread apart and stay small while the athlete's star swells to the size and place of the centre star of their network, and the network then fades in round it (2 s flight, `FLIGHT_MS`; 0.7 s fade, `FADE_IN_MS`). **Center on …** instead dives into the opponent's star while their network loads.
- **Behind a network**: the field stays as a far-off layer, dimmed to 70%, that moves 35% as far as the network when it is dragged and zooms more gently (`DRIFT`, `DRIFT_ZOOM`). **New search** flies back out to the whole field.
- **Keys**: the arrow keys move the view as dragging does, toward the arrow pressed (two at once go diagonally), at up to 700 px a second (`PAN_PX`), building up over a quarter of a second so a tap nudges it; held for 2 seconds with a record box open, they close it, as a drag does. On the table of races, Esc does what **Return to the H2H Network** does.

API used by the page:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/h2h/athletes?q=<text>` | Up to 12 name suggestions with athleteId, PB, years, opponents, peak rating, `same_name`, `exact` and `fuzzy` |
| GET | `/api/h2h/network/<athleteId>` | The athlete plus each opponent's wins, losses, draws, rate, difference and peak rating |
| GET | `/api/h2h/field` | The Head-to-Head Network page's field: every athleteId in the race table, ascending, each as its gap from the one before (`ids`), and one letter per athlete for the star colour, `g`, `b` or `w` (`tiers`) |
| GET | `/api/h2h/races/<athleteId>/<opponentId>` | Every race the two ran together, newest first: date, venue (repaired), round, `final`, both results and places, wind, winner (`athlete`, `opponent` or `draw`), the athlete's win rate after the race and its change over all races (`rate`, `change`) and, for finals, over finals only (`final_rate`, `final_change`); plus `record` and `final_record` from cumulative_h2h_records |

Each web worker builds its search index on first use, which takes about a second. It rebuilds when the head-to-head or race tables are reloaded, when the Glicko ratings are rebuilt, or every 10 minutes.

## Athlete search and athlete pages

The home page (`/`) has a search box, **Search for an athlete**, in the same style as the Head-to-Head Network's. It covers every athleteId in `rankingdata`, not just those with head-to-head records. Suggestions are ranked and grouped as on the Head-to-Head Network page, with "Did you mean" names for typos and a heading for athletes who share a name, but show the flag and code of the athlete's country, e.g. `(JAM)`, in place of the number of opponents. Choosing one opens their page.

The athlete page (`/athlete/<athleteId>`) shows, in a window like the Head-to-Head Network's top-left one:

- name, flag and country name (the country of their most recent race)
- date of birth, as "August 21st, 1986", and age today (`dateOfBirth` is M/D/YYYY in the data)
- personal best and season best for their most recent year with a race, both wind-legal (wind ≤ +2.0). With no legal mark, the best wind-aided one is shown with `w`
- Glicko rating: the current rating (`athlete_ratings.rating`) and the peak (highest `rating_after`) when their last race is no more than 18 months before today (`CURRENT_RATING_MONTHS` in `app/athletes.py`); otherwise only the peak

To its right (below it on a narrow screen), **Championships** has three parts side by side: **Olympic Games**, **World Championships** and **National Championships** (on a phone, National Championships goes under the other two). Every race with `competition` "OG", "WC", "NC" or "OT" (Olympic Trials, which count with the National Championships) that is the meet's main final, and whose place (the first number of `pos`) is 1, 2 or 3, is a prize under its championship, oldest first (`CHAMPIONSHIPS` and `main_finals()` in `app/athletes.py`). Some meets, mostly national championships, run several finals (B finals, junior or para races) and the main one is not always "Final 1": Jamaica's championships ran it as "Final 3" in 2024 and "Final 2" in 2025, with "Final 1" a slower race. So each meet's main final is, among the rows whose `Round` starts with "Final" across all its days, the race with the fastest result in it (then the one with more runners). A meet is a `competitionId`, or the venue and date for the few rows without one. This is worked out once for every meet with an OG, WC, NC or OT row and cached like the athlete index. It picks a final other than "Final 1" at 21 meets, all national championships. The prizes:

- Olympic Games and World Championships: a gold, silver or bronze medal, with its `yearOfResult` in the middle of the disc.
- National Championships: a rosette, blue for 1st, red for 2nd and white for 3rd, with the `yearOfResult` and, under it, the code of the `venueCountry` (the nation whose championships they were; it differs from the athlete's own country in about 4% of NC rows) on its badge.

Hovering over a prize shows the result, wind, venue (with the country's name for national championships) and date; an Olympic Trials rosette says "Olympic Trials" after its place, since it looks the same as a national championships one. A part with none says "No medals" or "No ribbons". Olympic Games and World Championships are as wide as their medals in a row; National Championships takes the rest of the width and wraps its rosettes onto more rows.

When any part's medals or rosettes don't fit on one row, the page opens with only each part's first row showing, and an expand button (`static/icons/expand_icon.svg`, shown white) under the parts. Pressing it shows them all and turns the arrow to point up; pressing it again shows only the first rows again. Whether anything runs over is worked out in the browser (`static/athlete_medals.js`) from the window's width, again whenever it is resized, so the same athlete can have the button on a phone and not on a wide screen. While folded, the window keeps its unfolded width, so the button doesn't move. Without JavaScript, everything shows.

The pictures are drawn SVGs in the repository:

- `static/medals/gold.svg`, `silver.svg` and `bronze.svg`, each a disc on a V of ribbon, with `static/medals/medals.css` saying where the disc is (the year goes in its middle).
- `static/ribbons/blue.svg`, `red.svg` and `white.svg`, each a rosette with a plain badge, with `static/ribbons/ribbons.css` saying where the badge is (the year and country go there).

Each set is three PNGs of one size with the disc or badge in the same place. Replacing a picture and rebuilding updates them.

Below them, a second window, centred across the page, shows the athlete's **results** for one year, newest first (same-day races finals first). The **Year** menu lists every year they have a result in and opens on the most recent. Every year is sent with the page, so changing the year switches the table at once without reloading (`static/athlete_results.js`); the year goes in the URL (`?year=2009`), and a link with it opens on that year. Above a line, beside the Year menu, are that year's values:

| Header | Value | Shown as |
|---|---|---|
| ST% (Percentage of Sub-10 Runs) | `Sub10Rate-Regular-Seasonal` on the year's last row | percentage |
| AFP (Average Finishing Position) | mean of the year's Position column | 2 decimals |
| AMP (Away Median Position) | `AwayMedianPlacement` on the year's last row: the median place of the year's races abroad; — with none | 1 decimal |
| HMP (Home Median Position) | `HomeMedianPlacement` on the year's last row: the median place of the year's races at home; — with none | 1 decimal |
| FTA (Finishing Time Average) | mean of the year's Result column | 2 decimals |
| PB (Personal Best) | `PersonalBest` on the year's last row | 2 decimals |
| SB (Season Best) | `SeasonBest` on the year's last row | 2 decimals |

The averages are over the values shown in the table, skipping blanks. "Last row" is by date then import order, the order `app/features.py` computes those columns in, so it is the season-end value even when two races share the year's last date. A value with nothing behind it shows as —.

Under the line, each race shows Date (M/D/YYYY), Venue, Country (the venue's, with its flag), Round, Result, Wind, Position (the place from `pos`) and Competition.

**View time-corrected results**, beside SB, opens a popup that explains time-corrected results, with a green **OK** and a red **Cancel**. Once OK has been clicked, the button switches straight to time-corrected results until the page is loaded again. OK swaps in the time-corrected values: Result becomes `time-corrected` and Wind 0.0 on every row, and ST%, FTA, PB and SB become `Sub10Rate-Time-Corrected-Seasonal`, the mean of the time-corrected results, `PersonalBest_Corrected` and `SeasonBest_Corrected`. AFP, AMP, HMP, the column names and the other columns stay the same. The button then reads **Return to raw results**, which switches back. Both sets of values are in the page, so this needs no request, and it stays on when the year is changed. Cancel, Esc or a click outside the box closes the popup.

The menu in place of the window's heading switches between **Results** and **Progression** (`?view=progression`, no reload). Progression widens the window to the page's width and shows:

- **Glicko Ratings Progression** (`static/athlete_chart.js`, SVG): the rating after each race (`rating_after` in `rating_history`), with a circle on the curve for every race. Same-day races sit a quarter of a day apart so each can be clicked. The x-axis, **Date**, shows years, or months or days once zoomed in. The y-axis, **Glicko Rating**, covers the ratings the athlete reached. Dragging over the graph zooms to the dragged box; a drag flatter than 16px zooms the dates only and fits the ratings to them. The scroll wheel, a pinch and the + and − keys zoom both axes, and double-click, 0 or **Reset** shows the whole career. **From … to …** zooms to those dates and follows every other zoom. Clicking a circle (or the arrow keys) shows the date, venue and country, round, result, place, and the rating after the race with its change from before it, green for a gain and red for a loss. Result, place and country come from the race table, matched on venue, date and round, because `glicko_rankings.results` leaves them empty. The data is fetched the first time the graph is shown.
- **Personal & Season Best Progression**, to its right: each year's `PersonalBest` and `SeasonBest` at the end of the year, oldest first.

Countries are listed in `app/countries.py` by World Athletics code. The flags in `app/static/flags` are named by code: most are flag-icons' 4x3 SVGs (MIT, `LICENSE` there). URS, YUG, AHO and the plain flag for ANA (Authorised Neutral Athletes) are drawn by hand. A new code in the data shows the code without a flag until it is added to both.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/athletes?q=<text>` | Up to 12 name suggestions with athleteId, country, PB, years, peak rating, `same_name`, `exact` and `fuzzy` |
| GET | `/api/athletes/<athleteId>/ratings` | The Glicko rating after each race, oldest first: date, venue, country, round, result, place, `rating_before`, `rating_after`. 503 until `flask build-glicko` has been run |

The index is cached per web worker and rebuilt as the Head-to-Head Network's is.

## Leaderboards

`/leaderboards` lists every athlete's season best in one season, fastest first, in a window like the athlete page's results. The **Season** menu picks the year (the most recent by default, or `?year=`). The page fetches the list from `/api/leaderboards/<year>` and adds rows 200 at a time as the table is scrolled. The table's columns have fixed widths, so they stay put as rows are added and Date stays in the window; Sprinter and Venue share the room the other columns leave, and the rare name or venue too long for it ends in "…", shown in full on hover. On a screen too narrow for the table (phones), it scrolls sideways. Changing either menu swaps the list without reloading and puts `?year=` and `?wind=all` or `?wind=corrected` in the address.

Under the Season menu, the search (**Enter a sprinter's name.**) finds a sprinter in the list shown: Enter scrolls the table to their row and highlights it. Each word typed must start one of the name's words, in any order, ignoring case and accents ("bolt", "usain b"). When several sprinters match, it says which one of how many is shown, and Enter again goes on to the next. The **✕** (or Esc) clears the search and scrolls the table back to the top. The search stays while the season, dates, list or menus change, and finds the sprinter in the new list.

**From … to …**, between the Season menu and the buttons, replaces the season with any date range (both days included) in every list. Changing either date sets the Season menu to **XXXX** and puts `?from=&to=` in the address in place of `?year=`; the menu still lists every year under XXXX, and picking one goes back to that whole season (dates of January 1 to December 31 of a year are that season too). **Reset** goes back to the season picked last (the most recent one when the page was opened with a date range). The dates use the same calendar as the Progression graph's range (see [Date range calendar](#date-range-calendar)). Over a date range:

- Season Best is the best mark in the range (time-corrected: the fastest `time-corrected` result in it).
- Glicko Rating is the `rating_after` of the athlete's last rated race in the range, so the last one on or before the end date.
- Finishing Time Average is the mean of the results in the range.
- Percentage of Sub-10 Runs is the share of the results in the range with `is_sub10_windlegal` (time-corrected: `is_sub10_time_corrected`), the flags the `Sub10Rate-*-Seasonal` columns average.
- There is no 3-result minimum, since a range may end before enough races could have been run.

| Column | Value |
|---|---|
| Rank | Place in the list by season best, starting at 1. Athletes with the same season best share a rank, and the next rank skips (1, 1, 3) |
| Season Best | The athlete's fastest `result` in the season: wind-legal (`wind <= 2.0`, the rule `SeasonBest` uses) by default. With **Time-corrected**, `SeasonBest_Corrected` at the end of the season (the fastest `time-corrected` result, at any wind) |
| Wind Reading (m/s) | `wind` of that race. The menu in the heading switches between **Wind-legal only**, **All (incl. wind-aided)** and **Time-corrected**, which shows 0.0 for every race |
| Sprinter | The athlete index's name, linked to the athlete page. When another athleteId has the same name, the athleteId follows in gray parentheses |
| Country | Flag and code from `country` on the season-best row |
| Date of Birth | `dateOfBirth`, as M/D/YYYY |
| Position | The first number in `pos` |
| Round | `Round` of that race, e.g. Final 1 |
| Venue, Date | `venue` (repaired with `fix_mojibake`) followed by the venue's country flag and code from `venueCountry` in parentheses, e.g. Berlin (🇩🇪 GER), and `date` of the season-best race, as M/D/YYYY |

An athlete who ran their season best more than once is listed with the first time. With Time-corrected, Position, Round, Venue and Date are those of the race with the fastest time-corrected result. Ties are ordered by lower wind reading first (a headwind before a tailwind), then the earlier race, then name.

**Glicko Ratings**, beside the Season menu, swaps the season bests for the season's Glicko ratings, highest first (`?board=glicko`). The button then reads **Season Bests**, which switches back, and the Season menu works the same in every list. The ratings list has everyone with a rated race in the season, in these columns:

| Column | Value |
|---|---|
| Rank | Place in the list by rating, starting at 1. Equal ratings (to the tenth) share a rank and are listed by name |
| Glicko Rating | `rating_after` of the athlete's last race in the season (`rating_history` in glicko_rankings, in race order), truncated to a whole number. Where another athlete in the season's list has the same whole number, the truncated tenth follows in gray parentheses, e.g. 1840 (.4) |
| Sprinter, Date of Birth | As in the season bests |
| Country | Flag and code from `country` on the athlete's last race of the season |

**Finishing Time Average**, beside Glicko Ratings, swaps in the season's finishing time averages, fastest first (`?board=fta`). Its button then reads **Season Bests**, which switches back. For a season, the list has everyone with at least 3 results in it (`FTA_MIN_RACES` in `leaderboards.py`), in these columns:

| Column | Value |
|---|---|
| Rank | Place in the list by average, starting at 1. Equal averages (to the hundredth shown) share a rank, ordered by the unrounded average, then name |
| Finishing Time Average | The mean of the athlete's results in the season, each to the hundredth, as the athlete page's FTA. The menu in the heading switches between **Raw results** and **Time-corrected** (`?fta=corrected`), the mean of their `time-corrected` results. Hovering over a value shows the number of races |
| Sprinter, Country, Date of Birth | As in the Glicko ratings |

**Percentage of Sub-10 Runs**, beside Finishing Time Average, swaps in the season's percentages of sub-10 runs, highest first (`?board=st`). Its button then reads **Season Bests**, which switches back. For a season, the list has everyone with at least 3 results in it (`FTA_MIN_RACES`), in these columns:

| Column | Value |
|---|---|
| Rank | Place in the list by percentage, starting at 1. Equal percentages (to the tenth shown) share a rank, ordered by finishing time average (raw or time-corrected, as the menu), then name |
| Percentage of Sub-10 Runs | `Sub10Rate-Regular-Seasonal` on the athlete's last row of the season (by date and import order, as `features.py` computes it), as a percentage: wind-legal results under 10.00 out of all results. The menu in the heading switches between **Raw results** and **Time-corrected** (`?st=corrected`), which uses `Sub10Rate-Time-Corrected-Seasonal`. Hovering over a value shows the number of races |
| Sprinter, Country, Date of Birth | As in the Glicko ratings |

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/leaderboards/<year>/averages?mode=raw\|corrected` | The season's finishing time averages: `rank`, `fta`, `races`, `id`, `name`, `same_name`, `country`, `country_name`, `flag`, `dob` |
| GET | `/api/leaderboards/range[/ratings\|/averages\|/sub10]?from=YYYY-MM-DD&to=YYYY-MM-DD` | Any of the lists below over a date range, with the same `wind` or `mode` |
| GET | `/api/leaderboards/<year>/sub10?mode=raw\|corrected` | The season's percentages of sub-10 runs: `rank`, `pct`, `fta`, `races`, `id`, `name`, `same_name`, `country`, `country_name`, `flag`, `dob` |
| GET | `/api/leaderboards/<year>/ratings` | The season's Glicko ratings: `rank`, `rating` (truncated to a tenth), `whole`, `tenth`, `shared`, `id`, `name`, `same_name`, `country`, `country_name`, `flag`, `dob`. 503 until `flask build-glicko` has been run |
| GET | `/api/leaderboards/<year>?wind=legal\|all\|corrected` | The season's list: `rank`, `result`, `wind`, `id`, `name`, `same_name`, `country`, `country_name`, `flag`, `dob`, `place`, `round`, `venue`, `venue_country`, `date`. 404 for a year with no results |

Season lists are cached per web worker and rebuilt as the athlete index is, including after the Glicko ratings are rebuilt; the last 32 date-range lists are cached too.

## Placement Prediction Model

The **Placement Prediction Model** page (named Model Results until November 2026) (`/models`) shows one model, **LightGBM v3 w/ peaking** (`?model=lightgbm_v3_peaking`, the default; any other `?model=` shows it too), above its script's code (`/models/lightgbm_v3.py` serves it as plain text). It needs five scripts, and only these:

- `app/lightgbm_v3.py`: the model. LightGBM lambdarank with the LightGBM tuning's dart trial 68 settings (`DART_68`), the v3 inputs (slow races, consistency, home, coasting in early rounds) and, with `--peaking`, the 14 PeakingAbility features. It also gives win and podium probabilities (its scores as Plackett–Luce strengths, rescaled on 2023) and the test races' championship finals. Results go to `_lightgbm_v3_peaking_results`. (Without `--peaking`, `--champs` or `--cumulative` it fits the other v3 variants, whose tabs were removed.)
- `app/model_results.py`: the data, the split, the "before the race" features, the v3 and peaking inputs, and the scores (it also still fits the original XGBoost, CatBoost and LightGBM models when run itself).
- `app/features.py`: the derived columns of `rankingdata`, and the peaking columns' names.
- `app/bradley_results.py` and `app/plackett_results.py`: the Bradley–Terry and Plackett–Luce models; `lightgbm_v3.py` uses their race arrays and their win and podium probabilities. They still run on their own but have no tab.

Run from a package of only those five files (and an empty `__init__.py`), `lightgbm_v3.py --peaking` reproduces the saved results exactly. `app/lightgbm_tuning.py` (below) found dart #68's settings; the model doesn't import it.

The data, features, feature sets, split and scores below are shared by all these scripts (they import them from `model_results.py`). They train on the races from 1980 on.

- **Races**: the rows of `rankingdata` with the same venue, date and `Round`, with 2 or more athletes (80,769 races, 329,504 rows). The actual order is by place (the first number in `pos`), then by time where places repeat; athletes level on both share the place.
- **Features**: `PersonalBest`, `SeasonBest`, `PersonalBest_Corrected`, `SeasonBest_Corrected`, `time-corrected`, `PreviousPlacement`, `PerformanceMovingAverage`, `PerformanceMovingAverage_Time-Corrected`, `Sub10Rate-Time-Corrected-Seasonal`, `Sub10Rate-Regular-Seasonal`, `PlacementAverage`, `AwayMedianPlacement`, `HomeMedianPlacement`, `LastRaceDays`, `GlickoRating` (the `rating_after` in `glicko_rankings.rating_history` for the race; that table has one row per athlete per race, matched on athlete, venue, date and round), and four of the race's conditions: `wind`, `RoundStage` (the `Round` column as a stage: heat 0, quarterfinal 1, semifinal 2, final 3; the heat or final number is dropped), `ageDuringResult` (ages outside 12–60, a few wrong dates of birth, count as missing) and `altitude`. `PreviousResult` (the previous race's raw time) is left out.
- **Race conditions**: a race is a venue, date and round, so `RoundStage` and `altitude` are the same for everyone in it, and `wind` is too except in the few races (about 2%) that group several heats. They can't put one athlete ahead of another in a race on their own, so the ranking models can only use them in combination with other features (e.g. age mattering more in finals); the regression models use them to predict times. In the Bradley–Terry and Plackett–Luce models, which compare athletes within a race, `RoundStage` and `altitude` get weight 0.
- **Two feature sets**, each a separate run of the six models, switched with the buttons at the top of the page:
  - **Before the race** (the default): only what was known before the race. `PersonalBest`, `SeasonBest` and their corrected versions, the seasonal sub-10 rates and the home and away medians are rebuilt from the athlete's earlier races. `time-corrected` becomes the previous race's, `GlickoRating` becomes the athlete's `rating_after` from their previous race, and `PlacementAverage` is worked out again in race order (date, then round, then import order). The other columns already leave the race out and are used as stored.
  - **As stored**: the columns as they are. Several of them count the race being predicted (`time-corrected` is its own time, adjusted for wind and altitude), so these results show how much that gives away rather than how well a race can be predicted.
- **Split by date**: races from 1980 to the end of 2022 train the models (races before 1980 still count toward later races' features, such as personal bests), 2023 decides when to stop adding trees (early stopping), and 2024–2025 is the test set every result comes from.
- **Regression**: predict each athlete's `result`, then order the race by it (XGBoost `reg:squarederror`, LightGBM `regression`, CatBoost `RMSE`). Reports RMSE and MAE in seconds.
- **Learning to rank**: XGBoost `rank:pairwise`, LightGBM `lambdarank` and CatBoost `YetiRank`, with each race as a group and the label higher for better finishers (the number of athletes behind).
- **Scores**:
  - **Placement accuracy**: correct places out of all predicted places.
  - **Winner**: races whose predicted winner won.
  - **Whole race**: races with every place right.
  - Placement accuracy is also broken down by the number of athletes in the race, and by championship: National Championships (NC), Olympic Games (OG), World Championships (WC), Olympic Trials (OT) and all other races. A race counts under a championship when any of its athletes' rows has that `competition` code (the most common one if there are several).
  - Baselines for comparison: random order, ordering by personal best before the race, and predicting every time as the training mean.
  - **Winner and podium as yes/no predictions** (boosted models only): the predicted winner is the athlete placed 1st, the predicted podium the top 3 (races of 4 or more). **Precision** (predicted winners who won), **recall** (actual winners predicted), F1, and **ROC-AUC** within races: of every pair of a winner (podium finisher) and another athlete in the same race, the share the model scored the right way round (0.5 is guessing). Regression models score by predicted time. With the personal-best and random-order baselines.
- **Feature importance for the placements**:
  - **Permutation importance** (`sklearn.inspection.permutation_importance`): the percentage points of placement accuracy lost when one feature is shuffled among the test athletes, over 5 shuffles.
  - **Split gain** (information gain): XGBoost `total_gain`, LightGBM `gain` and CatBoost `PredictionValuesChange`. Boosted trees split on the gain in their loss rather than on a Gini index.
- **SHAP** (`shap.TreeExplainer`) for the regression models, on 2,000 test athletes:
  - each feature's mean |SHAP| in seconds, with an arrow for whether higher values make the predicted time slower or faster;
  - a summary plot per model of 300 of them, coloured by the feature's value.

**LightGBM tuning** (`app/lightgbm_tuning.py`; its tab has been removed, and the results are in `_lightgbm_tuning_results`). It searches the LightGBM regression and lambdarank models' settings with Optuna, on the boosted models' data, "before the race" features and split. `--approaches ranking` tunes only the lambdarank models.

- Each trial fits a model on the training races and is scored on the 2023 races' placement accuracy, which the search maximises. The test races aren't used to choose; each trial's test accuracy is recorded only to show how far validation gains carry over, and the chosen settings are scored on them.
- Searched: `num_leaves` (7–255), `min_data_in_leaf` (5–1,000), `feature_fraction` (0.3–1), `lambda_l1`, `lambda_l2` and `min_gain_to_split` (0–10), `path_smooth` (0–100), `max_bin` (15–1,023), row sampling (bagging with `bagging_fraction` 0.3–1, or GOSS with `top_rate` and `other_rate`), `linear_tree` (with `linear_lambda`) and `extra_trees`. The penalties are on log scales whose bottom (1e-8) counts as 0.
- **Monotone constraints** (with linear trees off): none, "times" (the predicted time rises with each of the seven time features: personal and season bests, their corrected versions, the time-corrected time and the two moving averages) or "times + rating" (also falling with the Glicko rating and the two sub-10 rates), with signs flipped for ranking. The directions are the features' Spearman correlations with the time on the training races. When constrained, `monotone_constraints_method` (basic, intermediate, advanced) and `monotone_penalty` (0–3) are searched too. They aren't searched with linear trees: LightGBM accepts both but constrains only the splits, and each leaf's linear model can slope the other way (in a test, 44 of 60 such fits weren't monotone).
- Each boosting type is its own study per approach, so each gets a full search: **gbdt** (learning rate 0.05 and early stopping, as `model_results.py`; up to 400 trials), **dart** (no early stopping, so its trees, 100–1,200, learning rate, 0.02–0.6, and `drop_rate` are searched too; up to 100; until 2026-11-29 the ranges were 100–800 and 0.02–0.3) and **rf** (a random forest, which LightGBM only allows with bagging; up to 150). Each study starts from `model_results.py`'s settings, then 20 random trials, then Optuna's multivariate TPE sampler.
- **Every fit is deterministic** (`deterministic`, `force_col_wise` and a fixed `num_threads`). With `linear_tree`, LightGBM's multithreaded fits otherwise differ between identical runs: in the first full run, ranking's best trial (dart, linear trees) scored 48.30% on validation in the study and 48.08% when refitted with the same settings, and a search over hundreds of trials picks out such lucky runs. The current settings score exactly as on the Gradient boosting tab either way.
- **Time limits use `perf_counter`**, not Optuna's `timeout`, which is by the wall clock: in the first full run the computer went into standby, and on waking the clock had moved 70 minutes, so a study with a 60-minute limit stopped after 5 trials (62 s of work).
- `max_bin` and `linear_tree` are fixed when LightGBM bins the data, so a Dataset is built for each combination and reused, with `feature_pre_filter` off so it serves every `min_data_in_leaf`.
- **The widened dart ranges** (ranking only, 2026-11-29, on the current race key, so its numbers aren't comparable with the table below): the best trial was dart #97 (learning rate 0.29, 1,100 trees), 49.19% validation and 48.95% test, against dart #68's 49.00% and 48.91% on the same data. More trees, not a higher learning rate, gave the gain: 83 of 100 trials took 850 or more trees, and rates above 0.3 were no better. In LightGBM v3 w/ peaking, #97 (which has no monotone constraints) was +0.04 points on test and worse on the Olympic and World Championship finals, so the model keeps dart #68.
- **Results** of the first run (every study ran its full trials; each best trial refitted to exactly its study score):

  | | Current settings | Tuned (best on validation) |
  |---|---|---|
  | Ranking (lambdarank) | 46.96% validation, **47.25%** test, 229 trees | dart trial 68: 48.33% validation, **48.13%** test, 550 trees |
  | Regression | 46.34% validation, **46.36%** test, 426 trees | gbdt trial 217: 46.90% validation, **46.45%** test, 1,984 trees |

  - Ranking gains 0.88 points on the test races, with winners 68.3% (from 67.5%) and podium F1 0.788 (from 0.785). Regression's 0.56-point validation gain mostly doesn't carry over (+0.09; winners 66.1% from 65.9%), so it is near what these 19 features allow. The best regression on test is another unconstrained gbdt (trial 334, bagging: 46.67% validation, 46.54% test).
  - Tuned ranking: dart with **monotone constraints** ("times + rating", advanced method, penalty 0.66), 12 leaves, `min_data_in_leaf` 744, GOSS, extra trees, learning rate 0.27, `drop_rate` 0.02, `lambda_l1` 1.3, `lambda_l2` 3.8, `max_bin` 511: small, constrained trees. The best unconstrained trial (gbdt 99: 82 leaves, `min_gain_to_split` 3.7, `lambda_l1` 5.4) scores 48.02% on test.
  - Tuned regression: gbdt, 11 leaves, `min_data_in_leaf` 224, GOSS, `lambda_l1` 2.0, `lambda_l2` 4.8, `feature_fraction` 0.74, `max_bin` 511, no linear trees and no constraints.
  - **Monotone constraints help ranking slightly and hurt regression**, as with CatBoost. Ranking's median validation accuracy is 47.93% with "times + rating" (100 trials), 47.79% with none (347) and 47.53% with "times" (45); the two best refitted trials on test are constrained (48.13% and 48.02%), though the gain over the best unconstrained (48.02%) is about 0.1 points. For regression the medians are 46.64% with none (386 trials), 46.42% with "times" (73) and 46.25% with "times + rating" (33), and every constrained trial refitted scores 46.05–46.21% on test, below the unconstrained ones. The three constraint methods are within about 0.15 points of each other.
  - **dart** wins for ranking (above) but not for regression (best 46.83% validation, 46.12% test, trial 95, constrained on times). **rf** is clearly worse: 46.43% ranking, 45.51% regression on test.
  - **GOSS** suits both: chosen in 480 (ranking) and 476 (regression) of 650 trials, with median validation accuracies of 47.8% and 46.6%, against 45.8% for bagging in each.
  - **Linear trees** lost: only 158 of 650 trials in each approach, with median validation 45.9% (ranking) and 45.8% (regression), about 1.9 and 0.8 points below trees without them; for regression dart they explain 79% of the variation. (In the earlier, non-deterministic run the best regression used them.) **Extra trees** were mostly rejected (241 of 650 ranking trials, median 46.1% against 47.8%; 104 regression trials, 46.5% against 46.6%) but are in the best ranking model.
  - fANOVA importance (gbdt): for ranking, `num_leaves` explains 74% of the variation in validation accuracy, then `feature_fraction` (9%) and `lambda_l1` (5%). For regression, `max_bin` explains 55%, then `min_data_in_leaf` (12%) and `num_leaves` (8%). (Optuna's fANOVA leaves out settings not in every trial, so the monotone settings aren't ranked.)
  - Every study ran its full trials (ranking: gbdt 400 in 20 min, dart 100 in 18 min, rf 150 in 2 min; regression: 51, 39 and 9 min); the whole run took 2 h 22 min.
- The tab shows the current settings against the best trial on the test races (with the boosted models' field-size, championship, winner and podium tables), the best trial for each choice of boosting type, row sampling, linear trees, extra trees, monotone constraints and constraint method, the settings side by side, each study's top trials, a plot of every trial's validation against test accuracy, and Optuna's fANOVA importance of each setting. Results go to `_lightgbm_tuning_results`.

**CatBoost optimization** (formerly `app/catboost_tuning.py`, now deleted; a record of its last run). The CatBoost RMSE and YetiRank models on the boosted models' data, "before the race" features and split, chosen on the 2023 races' placement accuracy as the LightGBM tuning.

- **What CatBoost 1.2 allows on the CPU** (each tested): Ordered boosting and monotone constraints only with `SymmetricTree`; the score functions `Cosine` and `L2` only (`NewtonCosine` and `NewtonL2` are GPU-only); `nan_mode` `Min` or `Max` (`Forbidden` fails, since most features have missing values). Every bootstrap type works with both losses. `min_data_in_leaf` only affects Depthwise and Lossguide trees, `max_leaves` only Lossguide.
- **Combinations**: every allowed combination of `grow_policy` (SymmetricTree, Depthwise, Lossguide), `boosting_type` (Plain, Ordered), `bootstrap_type` (MVS, Bayesian, Bernoulli, No) and `score_function` (Cosine, L2), 32 per approach, each fitted once with the current tree settings (depth 6, CatBoost's defaults otherwise) and the bootstrap types' default strengths (MVS and Bernoulli subsample 0.8 and 0.66, Bayesian `bagging_temperature` 1). The default combination (SymmetricTree, Plain, MVS, Cosine) reproduces the Gradient boosting tab's CatBoost models exactly.
- **Search**: one Optuna study per grow policy and approach (up to 150 trials for SymmetricTree, 100 each for the others; 45/30/30 minutes for regression, 75/45/45 for ranking, since a ranking fit takes about 3 times as long). Searched: `depth` (4–10; Depthwise to 12, Lossguide to 16), `l2_leaf_reg` (0.001–100), `random_strength` (0.001–20), `rsm` (0.3–1), `border_count` (32–1,024), `nan_mode`, `score_function`, `bootstrap_type` with its `subsample` (0.3–1) or `bagging_temperature` (0.01–10), and per policy `boosting_type` and monotone constraints (SymmetricTree), `min_data_in_leaf` (1–1,000; Depthwise and Lossguide) and `max_leaves` (8–256; Lossguide). Each study starts from the current settings, then 20 random trials, then TPE, at the current learning rate (0.08) with early stopping.
- **Monotone constraints**: none, "times" (personal and season bests, their corrected versions, the moving averages and `time-corrected`, each forced to make a slower predicted time, or a lower ranking score) or "times + rating" (also `GlickoRating` and the two sub-10 rates, the other way). The directions are those of each feature's Spearman correlation with the time on the training races: at least +0.8 for the times, −0.69 for the rating, about −0.2 for the sub-10 rates.
- CatBoost's fits are deterministic for a seed and thread count (identical predictions on repeated fits), so a trial's refit scores the same; time limits use `perf_counter`.
- **Results** (4.6 hours; every best trial refitted to exactly its study score). Tuning didn't help on the test races: the search's validation gains (about half a point) didn't carry over.

  | | Current settings | Tuned (best on validation) |
  |---|---|---|
  | Ranking (YetiRank) | 47.51% validation, **47.77%** test, 370 trees | Depthwise trial 67: 48.00% validation, **47.72%** test, 450 trees |
  | Regression (RMSE) | 46.44% validation, **46.41%** test, 1,118 trees | Lossguide trial 45: 46.88% validation, **46.22%** test, 516 trees |

  - Winners: ranking 68.1% current against 68.0% tuned, regression 66.1% against 65.8%.
  - The 32 combinations at the current tree settings span under half a point on test (ranking 47.51–47.85%, regression 46.15–46.53%), about what a single fit varies by. Ordered boosting takes about 4 times as long and gains nothing: averaged over the SymmetricTree fits, 46.41% against Plain's 46.39% for regression and 47.67% against 47.76% for ranking. SymmetricTree has a small edge for regression (Depthwise and Lossguide 0.1–0.2 points lower); for ranking the three policies are even. Bootstrap type and score function make no consistent difference.
  - Monotone constraints hurt regression: they explain 68% of the variation in the SymmetricTree study's validation accuracy, the search dropped them after 16 of 150 trials, and the best constrained trials scored 46.04% ("times") and 46.12% ("times + rating") on test. For ranking, "times" did as well as no constraint but no better.
  - fANOVA importance: for ranking, `rsm` in the SymmetricTree study (42%), `min_data_in_leaf` with Lossguide (40%) and `depth` with Depthwise (35%); for regression with Lossguide, `l2_leaf_reg` (28%) and `max_leaves` (23%).
  - The ranking studies hit their time limits at 54, 83 and 67 trials (ranking fits take 30–60 s); with no validation gain carrying over to test, more trials are unlikely to change the result.
  - CatBoost's current settings beat LightGBM's (47.77% against 47.25% for ranking, 46.41% against 46.36% for regression), but the tuned LightGBM ranking model (48.13%, a monotone-constrained dart) beats every CatBoost fit, combinations and trials alike (the highest test accuracy of any, 47.90%).
- The script has been deleted; its last results are still in `_catboost_tuning_results`.

**Bradley–Terry model** (pairwise logistic regression; `app/bradley_results.py`). It uses the same features with `PreviousResult` added, on both feature sets. On the same split as the boosted models, 2023 picks its penalty.

- Each athlete's strength is a weighted sum of their features, and P(*i* finishes ahead of *j*) = 1 / (1 + e^−(strength*ᵢ* − strength*ⱼ*)).
- The weights come from a logistic regression with no intercept on the feature differences of every pair of athletes in a training race, each pair in random order. It's fitted by minimising log-loss with an L2 penalty.
- Missing values are filled with the training median, plus a "was missing" column per feature, and every column is standardised.
- C is picked from 0.001–100 by log-loss on the 2023 races.
- A race is ordered by strength.
- Its tab (since removed) had the same tables as the boosted models:
  - test results with log-loss on the test pairs (against 0.693 for guessing 50%) and the share of pairs ordered right, pooled over every pair (so bigger races, with more pairs, count more);
  - a head-to-head table: pairs right, log-loss and the **Brier score** of the pair probabilities, the mean of (1 − P(the athlete who finished ahead does))², with its Brier skill score against guessing 50% (Brier 0.25, which is also the base rate for pairs);
  - placement accuracy by field size and by championship;
  - permutation importance;
  - its weights per standard deviation, with odds ratios and the effect of a missing value, in place of split gain;
  - SHAP values of the strength in log-odds (`shap.LinearExplainer`), with a summary plot.

**Plackett–Luce model** (`app/plackett_results.py`). Same features, races from 1980, split and feature sets as the Bradley–Terry model, and the same strengths: a weighted sum of the athlete's features, prepared the same way (`PlackettLuce` extends `BradleyTerry` and changes only the fit).

- The model picks a race's finishing order from the front. The winner is athlete *i* with probability e^strength*ᵢ* / Σ e^strength over the field; second place is picked from those left in the same proportions, and so on. The probability of the whole order is the product of those picks.
- The weights minimise the negative log-likelihood (log-loss) per race of the training races' actual orders, plus an L2 penalty λ picked from 0–1 by log-loss on the 2023 races (`scipy.optimize.minimize`, L-BFGS, with the exact gradient). Athletes sharing a place are each picked from everyone at that place or behind (Breslow's handling of ties). The sums are kept as log-sum-exp, so strengths far apart don't underflow.
- For two athletes it gives the Bradley–Terry probability, logistic(strength*ᵢ* − strength*ⱼ*), but it learns from each race's whole order rather than from its pairs.
- Its tab (since removed) had the Bradley–Terry tables: test results with the log-loss per race (against log *n*! for every order equally likely, and as McFadden's pseudo-R²), and the same head-to-head table (pairs right, pair log-loss, pair Brier score and Brier skill score); placement accuracy by field size and championship; permutation importance, weights and SHAP values.
- **Win and podium probabilities**: P(win) = e^strength*ᵢ* / Σ e^strength; P(top 3) adds P(2nd) and P(3rd), summed exactly over who takes the places in front. Podium probabilities are scored on races of 4 or more athletes.
- **Rescaling**: the model's own probabilities are underconfident (athletes given 40–50% to win won 52% of the time), so each set is rescaled (Platt scaling): q = logistic(a · logit p + b), then scaled so each race's add up to 1 winner or 3 podium places, and capped at 1. a and b, one pair for the win and one for the podium, minimise the log-loss on the 2023 races. The unscaled probabilities are scored too, and shown beside the rescaled ones (a dashed line on the calibration plots).
- On the test races the probabilities are scored with:
  - the **Brier score**, the mean of (probability − outcome)²;
  - the **Brier skill score**, 1 − Brier ÷ a reference's Brier (1 is perfect, 0 no better than the reference), against two references: every athlete in a race given the same chance (1/*n* to win, 3/*n* for the top 3), and the base rate (every athlete given the share of all test athletes who won, or made the top 3);
  - log-loss, against the same equal chance;
  - a **calibration** table and plot: athletes binned by predicted probability, the mean predicted against the share who did it, and the athletes-weighted mean gap (calibration error).

**Deleted models.** `app/ridge_reg_results.py` (a ridge regression of each athlete's gap to the field), `app/bayesian_results.py` (the Bayesian hierarchical model, below), `app/bart_model.py` (BART on dart #68's trees) and `app/catboost_tuning.py` (above) were deleted on 2026-11-29, with their tabs. Their last results are still in their tables (`_ridge_results`, `_ridge_v2_results`, `_ridge_v3_results`, `_ridge_v3_cumulative_results`, `_bayesian_results`, `_bayesian_v2_results`, `_bayesian_v3_results`, `_bayesian_v3b_results`, `_bart_results`, `_catboost_tuning_results`), and saved posteriors in `posteriors/`. The Bayesian model's description is kept below as a record.

**Bayesian hierarchical model** (formerly `app/bayesian_results.py`, PyMC; deleted). It models each athlete's *time* and fits by MCMC. It uses the same races from 1980, test races and baselines; the priors do the penalty's job, so 2023 is only for rescaling the probabilities. By default it fits the "before the race" features only (`--feature-sets before stored` for both).

- **Likelihood**: time ~ StudentT(ν, μ, σ), so the odd slow race doesn't pull the fit around.
  - ν = 1 + exp(ν₀ + ν_slow · slow races + ν_races · races run). Slow races are the athlete's earlier races more than 0.30 s (time-corrected) slower than their best before them; fewer degrees of freedom mean heavier tails.
  - σ = exp(σ₀ + σ_c · consistency), the SD of their last 10 time-corrected results.
- **μ** is the sum of:
  - **ability** = α + β_avg · (the season's averages) + walk, one per athlete and calendar year. The averages are over the athlete's training races that season, of their PB and SB (time-corrected), Glicko rating, every covariate, and their shares of races at home and in early rounds. The **walk** carries what those don't explain between seasons: Normal(0, τ) in the first and Normal(the season before's, τ_walk · √years) after, with τ ~ HalfNormal(0.2) and τ_walk ~ HalfNormal(0.1);
  - β_Δ · the race's change in PB, SB and Glicko from the season's average;
  - **race conditions** ~ Normal(γ · (wind, altitude), σ_race), with σ_race ~ HalfNormal(0.2), one per race;
  - the athlete's **home advantage** (Normal(μ_home, σ_home), one per athlete) × (home − their share of races at home);
  - **coasting**: κ₀ · Δround + κ₁ · Δ(coasting so far × round). Coasting so far is their earlier heats', quarterfinals' and semifinals' mean time over their best, less their finals'. Round is heat 1, quarterfinal ⅔, semifinal ⅓, final 0;
  - **covariates** · β, each as the race's difference from the season's average: days since the last race, age and age², performance moving average (time-corrected), placement average, previous placement, seasonal sub-10 rate (time-corrected) and races run.
- **Between and within seasons**: every input that differs between athletes goes in twice, as above: its season average in the ability prior, and the race's difference from that average in μ. With the input in once, its coefficient and the abilities explain the same thing (a fast personal best or a fast ability make a fast athlete equally well). The sampler then has to move every ability with the coefficient: in the first full run, τ, the PB coefficient and α had R-hat 1.08–1.15.
- **Forecasts**: training ends in 2022 and the test races start in 2024. A test race's season has no fitted ability and its averages aren't known beforehand, so the race's own PB, SB, rating and covariates, all from before it, stand in for them, with β_avg. The walk steps on from the athlete's last fitted season; a new athlete's starts from τ. Home, round and coasting describe the race and not the athlete's form, so they're taken against the athlete's latest season. With an ability fixed per athlete and split at the athlete's career average, the model ignored form after 2022: a run of that design converged (max R-hat 1.02) but scored 41.4% on placement, and had Kishane Thompson last of 8 in the 2024 Olympic final.
- Covariates are standardised on the training races, with a missing value at the mean plus a "was missing" column. The effects of races with 3 or more athletes are sampled centred, and those of smaller races and the home effects non-centred.
- **The walk is sampled partially non-centred.** Each season's ability is sampled as t ~ Normal(λ·m, s^λ) with ability = m + s^(1−λ)·(t − λ·m), where m is the walk's mean, s its step's SD, and λ = prior variance / (prior variance + σ²/races) the season's own weight (Gorinova, Moore & Hoffman 2020): λ = 0 is non-centred, 1 centred. The scales come from the last full run: τ 0.020, τ_walk 0.012 and σ about 0.08. The walk moves about 0.012 s a year, little next to what a few races say (about 0.07 s each), so λ averages 0.07 and is under 0.25 in 99% of seasons.
  - The earlier form (`--walk split`) sampled every season of 3 or more races centred and the rest non-centred. There, τ_walk was set by the ~28,000 centred steps (posterior correlation 0.99 with their RMS), so it could only move as fast as all of them together.
  - On a 10% sample with NumPyro, the partial walk doubled τ_walk's effective sample size (17 → 35); with nutpie, it tripled it (46 → 152), with every R-hat under 1.03.
- **Preconditioning**: the season averages are strongly correlated (PB, SB, moving average and rating move together), so their coefficients are too, which NUTS's diagonal mass matrix can't correct. Each block of coefficients (β_avg; and β_Δ, β, μ_home, κ₀, κ₁ together) is sampled as w with β = L · w. Here L Lᵀ is a rough posterior covariance from the inputs' Gram matrix and the prior: a fixed dense mass matrix for the block. The prior stays Normal on β, and the model is unchanged. On a 25% sample, this and the centred races doubled the adapted step size. With the partial walk, the abilities move with β_avg, so its L comes from the season averages themselves, each season weighted by the walk's prior variance so far plus σ²/races. On a 10% sample the whitened β_avg came out nearly uncorrelated (condition number 3). The stiffest remaining block is the Student-t's ν and σ coefficients (correlations up to −0.80), which are not whitened.
- **Sampling**: nutpie's NUTS (`nutpie.compile_pymc_model(..., backend="jax")`) runs 4 chains, each with 500 tuning and 1,000 kept draws, with the trajectories capped at 2⁸ − 1 steps (tree depth 8). nutpie adapts its mass matrix from the gradients as well as the draws, and settles at depth 6 (63 steps a draw).
  - The first full run with this setup sampled in 84 minutes (5,058 s, 3.37 s a draw; mean tree depth 6.09, so each gradient took about 50 ms with 4 chains) and converged:

    | | Split walk, NumPyro (500 draws) | Partial walk, nutpie (1,000 draws) |
    |---|---|---|
    | τ_walk R-hat | 1.13 | 1.009 |
    | τ_walk bulk ESS | 29 | ≥ 364 |
    | Highest R-hat | — | 1.010 (α) |
    | Lowest bulk ESS | — | 364 |
    | Divergences | — | 0 |

    No athlete-season ability, race effect or home effect had an R-hat above 1.01.
  - The earlier setup was NumPyro with the split walk and 500 kept draws. Its trajectories hit the cap on every draw (255 steps), and τ_walk's effective sample size in the last full run was 29, at R-hat 1.13.
  - On a 10% sample (4 × 400 + 400 draws), the effective samples per minute of the worst parameter were: split + NumPyro 2.2, partial + NumPyro 2.8, split + nutpie 17.1, partial + nutpie 56.2. On a 25% sample, partial + nutpie ran 63 steps a draw with τ_walk at ESS 100–215 (R-hat 1.02–1.04) over two runs of 500 draws, hence 1,000.
  - `--sampler numpyro`, `--walk split` and `--backend numba` bring back the other options.
- **Cost per gradient** (logp and its gradient once). With Numba on one thread it's linear in the data: 1.7, 5.1, 9.9 and 20.4 ms at 10%, 25%, 50% and all of the races. With 4 chains at once, each gradient costs 2–2.3× as much from 25% up, because the chains compete for memory bandwidth (38.8 ms on the full data). JAX was about 18% faster than Numba inside nutpie on a 25% sample (11.2 against 13.7 ms with 4 chains), and the CPU device split below makes no difference to it.
- **Chains in parallel, with NumPyro**: each chain runs on its own JAX CPU device (`--chain-method parallel`, the default; the CPU is split into one device per core). On the full data, a gradient takes 9.6 ms for one chain alone. Measured as gradients per second over all chains:

  | Chains | Parallel | Vectorized |
  |---|---|---|
  | 1 | 104 | — |
  | 2 | 128 | 49 |
  | 4 | 157 | 67 |
  | 6 | 167 | 56 |
  | 12 | 158 | 47 |

  Each chain's gradient is itself multi-threaded, so 4 chains already use about 10 of the 12 cores. More chains add almost nothing, and `vectorized` (one batched computation) is 2–3× slower. `--chains` and `--chain-method` change them.
- **Monte Carlo over the posterior**: for each posterior draw, every test race is run once. Each athlete's time is drawn from their Student-t, with a new step of their walk per season; a new athlete has no home effect of their own, and each race gets a new race effect. Across the runs, that gives each athlete's chance of winning, of a podium place and of beating each rival. The win and podium probabilities are then rescaled as Plackett–Luce's are, on the 2023 races simulated the same way, with the unscaled scores kept beside them. The head-to-head probabilities aren't rescaled.
- **Scoring**:
  - The order by expected time gets placement accuracy and RMSE/MAE.
  - The simulated head-to-head chances get pairs right, log-loss, Brier and Brier skill score.
  - The win and podium probabilities get the Plackett–Luce model's Brier, Brier skill, log-loss and calibration tables and plots.
- **Posterior predictive checks** on the test races (the simulations above) and the training races (200 posterior draws with the fitted race effects):
  - summaries of the simulated against the actual times (mean, SD, percentiles, SD within a race, winning time, first to last, share slower than the slowest listed time), with Bayesian p-values;
  - a histogram of the actual times against the simulated ones;
  - coverage of the central 50/80/90/95% predictive intervals, and the PIT histogram.
- **Convergence**: divergences, R-hat and bulk/tail ESS for every population-level parameter (with 94% intervals and interval plots), and the worst R-hat and ESS among the athlete and race effects. Permutation importance is computed on the expected-time order.
- **Championship finals**: for each final of the test races' national championships, Olympic trials, Olympics and World Championships, every athlete's expected time, predicted place and win and podium probabilities, against the actual place and time. These are saved with the results and shown on the page.
- **The posterior** is saved to `posteriors/bayesian_<feature set>_<time>.nc`, a NetCDF file that `arviz.from_netcdf` reads. It holds the population-level parameters, each athlete's ability per season (labelled `athleteId` × 10000 + year), their home effects (by `athleteId`), each race's effect, the sampler's statistics, and each athlete-season's athlete, year, averages, training races and previous season, all as float32. It was about 950 MB with 500 draws a chain, and 1,902 MB with 1,000; `--no-posterior` skips it, and `--posterior <file>` scores a saved posterior again without sampling.
- **Version 2** (`--variant v2`, the "Bayesian hierarchical results v2" tab) keeps only the inputs whose permutation importance in the latest `_bayesian_results` run was at least 0.25 percentage points of placement accuracy. From the 2026-11-03 run, that's 8 of the 17: the moving average, PB, SB, wind, Glicko rating, races run, previous placement and altitude. Dropping an input also drops the parts of the model that only it fed (`restrict_inputs()`):
  - without `Home`, there are no home effects (no `z_home`, `home_mean` or `home_sd`);
  - without `RoundStage`, there's no coasting, and `CoastHistory` goes with it;
  - without `SlowRaces`, ν depends on races run only;
  - without `Consistency`, σ is one value for every athlete;
  - `AgeSquared` goes with `ageDuringResult`.

  The selection, with every input's importance and the run it came from, is saved with the results and shown in the tab. The results go to `_bayesian_v2_results`, and the posterior to `posteriors/bayesian_v2_<feature set>_<time>.nc`.

The ML libraries aren't in the site's image. They're in a separate image, the `models` stage of the Dockerfile with `requirements-models.txt`, run by the `models` service, which is in the `models` profile so `docker compose up` doesn't start it:

```
docker compose run --rm models app.lightgbm_v3 --peaking           # LightGBM v3 w/ peaking, the Model Results page's model (under a minute)
docker compose run --rm models app.lightgbm_v3 --peaking --no-save # print the accuracies instead of saving
docker compose run --rm models app.lightgbm_tuning --approaches ranking   # the LightGBM tuning, lambdarank only (up to about 2½ hours)
docker compose run --rm models                                     # the original boosted models (several minutes; no tab)
docker compose run --rm models app.bradley_results                 # the Bradley–Terry model (about a minute; no tab)
docker compose run --rm models app.plackett_results                # the Plackett–Luce model (about a minute; no tab)
```

The command is the module to run (`app.model_results` when it's left out), followed by its options. Each run adds a row to its script's table (the results as JSON); the page shows the latest row of `_lightgbm_v3_peaking_results`. They aren't datasets. The scripts read the Glicko ratings from `glicko_rankings`, so run `flask build-glicko` first. Run one LightGBM job at a time: two at once each try to use every core and slow each other down far more than twofold.

## Date range calendar

The From/to dates on the athlete page's Progression view and on Leaderboards open a calendar of the site's own (`static/date_picker.js`, `date_picker.css`) in place of the browser's: any `<input type="date" data-picker>` gets a calendar button inside its box. The month and the year each have ▲ (later) and ▼ (earlier) arrows. A click moves one month or year; held down, an arrow keeps going after 0.4 s, faster with each step (from 160 ms down to 25 ms between steps), so about 7 steps in the first second and 25–30 in the next; it stops at the earliest or latest date the box allows. Held Enter or Space on an arrow speeds up too. Picking a day sets the box and fires its `input` and `change` events, as typing a date does. In the calendar, the arrow keys move between days, Page Up/Down move a month later/earlier, matching the arrows (with Shift, a year), and Esc closes it; Alt+Down or F4 in the box opens it. Typing in the box works as before. The browser's own calendar icon is hidden in Chrome, Edge and Safari; Firefox gives pages no way to hide it, so there the calendar button sits over it.

On both pages, a "to" date earlier than the "from" date moves "from" to January 1st of the "to" date's year (on the Progression graph, no earlier than the athlete's first race), e.g. from 1/1/2025, changing "to" to 6/1/2024 gives 1/1/2024 to 6/1/2024. A "from" date later than "to" swaps the two.

## Notes

- Missing float values (`NaN` in the parquet files) are stored as SQL NULL, and they are exported as null.
- Date columns such as `date` and `dateOfBirth` are strings in the source files, so they stay as text.
- The `competition` column was repaired with `fix_mojibake.repair()` on 2026-10-20 (108 distinct values, 2,208 rows, e.g. `RÃ©sisprint` → `Résisprint`), both in `rankingData_static_reranked_wikiRounds.parquet` and in the `rankingdata` table, so a re-import keeps the fix. The originals were kept in a private backup, not in this repository.

## Layout

```
Dockerfile, docker-compose.yml, requirements.txt, requirements-models.txt (the models image only)
app/__init__.py   app factory, error handlers, `flask load-data` command
app/loader.py     parquet → PostgreSQL import (COPY) and PostgreSQL → parquet export
app/schema.py     dataset registry, column metadata, value validation
app/repo.py       CRUD and filter queries (shared by the API and the UI)
app/api.py        JSON API blueprint
app/views.py      HTML UI blueprint, with templates/ and static/
app/features.py   derived columns for rankingdata_static_reranked (generated columns + triggers)
app/compare.py    `flask compare-features` accuracy check
app/dbBuilder.py  `flask build-glicko`: Glicko ratings into the glicko_rankings database
app/glicko_db.py  read-only browsing and the SQL query page for glicko_rankings
app/sprinter_h2h.py   head-to-head tables (raw_h2h_results, cumulative_h2h_records)
app/h2h_network.py    search index and data for the Head-to-Head Network page (static/h2h_network.js, .css, h2h_field.js)
app/athletes.py       athlete search and athlete pages (static/athlete_search.js, athlete_results.js, athlete_chart.js, athlete_medals.js, athlete.css, flags/)
app/lightgbm_v3.py    LightGBM v3 w/ peaking (--peaking), the Model Results page's model, run by the models service
app/model_results.py  its data, features, split and scores (and the original XGBoost, CatBoost and LightGBM models)
app/bradley_results.py, plackett_results.py   Bradley–Terry and Plackett–Luce models; lightgbm_v3.py uses their probabilities
app/lightgbm_tuning.py   Optuna search of the LightGBM settings (found dart #68)
app/model_page.py     the Model Results page (templates/model_results.html, static/model_results.css)
app/leaderboards.py   season leaderboards (templates/leaderboards.html, static/leaderboards.js, leaderboards.css)
app/static/date_picker.js, .css   calendar for the date ranges (Progression and Leaderboards)
app/static/icons, medals, ribbons   the site's icons and the athlete page's medals and rosettes (drawn SVGs)
app/countries.py      country names and flags by World Athletics code
app/rankingSystem.py, novelty.py, fix_mojibake.py, schema_by_id.sql   rating maths and schema used by dbBuilder
```
