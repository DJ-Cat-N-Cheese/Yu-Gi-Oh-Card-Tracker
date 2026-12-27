# Automatic updates

The app fetches public data by itself, in the background, one job at a time. Nothing has to be started by
hand. Old data stays in use whenever a download fails.

![Updates](images/updates.jpg)

**System → Updates** shows what is current, asks when sources disagree, and has the parts **Exchange rates** and **Do it by
hand**.

| Job | Source | When | Where |
| --- | --- | --- | --- |
| Cardmarket prices (EUR) | Cardmarket's public price guide and product files | Once a night: between 04:00 and 04:45 German time (each installation has its own minute), then hourly until the new file is there. The two product lists only together with a new price file | `data/prices/raw/cardmarket/<date>.json.gz` |
| Exchange rates | European Central Bank, last 90 days; once every day since 1999 | Daily | `data/prices/rates.json` |
| Older US prices (needs py7zr from `requirements.txt`; the ready-made builds have it, see `THIRD-PARTY.txt`) | TCGCSV's archive, one day per week since February 2024 (about 150 files, 500 MB in all), and the exchange rates of that time | Once, after the first own day; never a file twice; not with less than 2 GB free | like the TCGplayer prices, about 40 MB; `data/prices/archive.json` lists the fetched days |
| TCGplayer prices (USD) | TCGCSV, one small file per set | Checked every 6 hours, fetched once a day | `data/prices/raw/tcgplayer/<date>.json.gz` |
| TCGplayer product list | TCGCSV, one small file per set | Weekly | `data/sources/tcgplayer_products.json.gz` |
| Set lists, regional codes, release dates | Yugipedia, one listing (about 18 requests) and the pages that changed | Daily; the first time some minutes, about 100 requests | `data/sources/yugipedia_sets.json.gz` |
| New sets, cards, artworks and rarities | YGOPRODeck, one version question; the set list and one file per card database language only when the version changed. Yugipedia for changed names and stats, ten cards per request | Daily | `data/db/`, see [Catalog.md](Catalog.md) |
| Pictures of sets | Yugipedia, one question for 50 sets, then up to 60 pictures a day, one at a time; the largest one that stands free is kept | Daily; for sets without a good picture again after 3 weeks | `data/sets/`, `data/sources/set_pictures.json` |
| Ban lists: TCG, OCG, Goat, Genesys points | YGOPRODeck, three requests; Konami for the Genesys page and, only if the TCG list is new, for its date | Weekly | `data/banlists/` |
| Values of cards and collections | nobody, works with the files above | After every change, at most once an hour, and once on a new day | `data/prices/`, see [Prices.md](Prices.md) |

When running from source on macOS and Linux, collecting prices, reading TCGplayer products, calculating
values and thinning price files each use a short-lived process. This releases the memory after each job.
Windows and packaged builds keep these jobs in the server. Set `OPENYUGI_JOBS_IN_PROCESS=1` to do the same
when running from source.

After a start the app waits one to five minutes and then catches up on everything that is overdue. Prices are
collected for **all** products, owned or not, so that a card bought later has its history. A Cardmarket day
that was missed cannot be fetched again: the files only exist for one day.

## Rules

- **Sanity checks.** A price file in which fewer than half of the products have a price is never a recorded day,
  for no source and however often it comes; the day is listed in `missing_days`. A download with more than 5 % fewer entries than the last good one or in an
  unknown format is refused, and so is one dated in the future. Refused price files are kept in
  `data/prices/raw/refused/`. If a price file keeps its smaller size on three days without a normal one in between, it is
  believed: that day and the two held back are recorded, marked with `smaller_than`. Until then `GET /api/v1/updates`
  shows it under the source as `smaller`.
- **Refusals.** A source that refuses the app (401, 403) is left alone for 15 minutes, then an hour, then a day at a time. Once
  in between the app still asks if a person wants something: with the two buttons for the pictures of sets, with the refresh of the card
  database, and with the link of a card or set to import. What runs by itself waits, also a run that goes on after a restart. If it only says that it answers this kind of question to nobody, nothing else stops. Yugipedia makes no scaled
  pictures for programs: the app asks for the original, at most 15 MB, scales it itself and keeps the result.
- **Ban lists.** A new list is refused if it is empty or not understood, has fewer than 100 (TCG), 90 (OCG), 40 (Goat) or
  300 (Genesys) cards, or less than 80 % of the cards of the newest one, or if more than 10 % of the Genesys names are not
  in the card database. TCG and Goat need their date. No source gives one for OCG and Genesys: these lists are saved under
  the day they were first seen, with `"date_is": "seen"`. The same content again makes no new list. A refused list is an
  error of the job, which tries again after a day; the Updates page shows it, and one press uses it all the same. Every
  change can be undone under "What changed", and an undone list does not return by itself.
- **Politeness.** Requests carry the app's name and the repository address (`contact`, configurable), never a
  browser's name. There is a pause between requests and unchanged files are not downloaded again. After an error the
  source is left alone for 15 minutes, doubling up to 6 hours (1 hour without a connection), and for a day after a
  refusal. A refusal therefore costs that day's Cardmarket prices, even if it was a short one. An app that dies during a
  job counts as a failure too, and a finished download is not fetched again after a crash.
- **One process per data folder.** A second app on the same folder waits (`data/sources/updates.lock`, shown as
  `other_process`) and finds the work done. If the first one crashed, the second takes over after three minutes. An app
  that cannot write to the folder for 90 seconds stops its job.
  `GET /api/v1/updates` still answers then and names the reason in `problem`. One limit: if a network drive stops
  answering altogether, the app can hang when it is closed and has to be ended by force.
- **One name and one spacing.** The first download of a card database, the set list and the pages of precon decks go through the same
  place as the daily jobs (`src/services/sources.py`), so they share the name, the pauses and a refusal.
- **Offline use.** The button **Download everything for offline use** at the end of the page loads every card picture (small and
  large) and set picture that is missing, to the same files as the pages. It says the size before, never starts by itself, needs
  1 GB more free space than that, and asks for one picture at a time with the usual pause, so it takes hours. After a refusal it
  waits 5 to 30 minutes, and ends after the fifth in a row. Stopped or interrupted, also by a restart, it goes on with
  the next press. What a source does not have is counted as not available and asked for again after three weeks
  (`data/sources/offline_pictures.json`). After 20 of these in a row it asks for up to three pictures that did come before; if
  none of them comes either, it ends and notes nothing.
- **Structure and starter decks** and what is in each opened one are kept in `data/sources/decks.json`. They show at once,
  also without a connection, and are asked for again in the background when somebody opens them after a week.
- **A site that does not answer holds no page.** A missing picture is waited for 2.5 seconds; its download goes on. After two
  pictures in a row without an answer nothing new is asked of that site for a minute. The page asks again by itself, after 2 seconds, after 6 more
  and then four times every 65.
- **Pages fetched on request** (a deck from YGOPRODeck, a price page) use the same honest name. A site that
  refuses it is not asked again for a day, and the app says so.
- **Currencies are never mixed.** Every file has one currency. Rates are kept by day; for a weekend the last rate
  before it is used, but none older than 7 days.
- **Privacy.** Cardmarket's data is for this installation only. Do not publish `data/prices/` or `data/sources/`.
- **History.** Each collected day is one entry in the audit log, by the actor "automatic updates".

## Switches

`config.json`, or `PATCH /api/v1/updates`:

```json
{"updates": {"enabled": true, "catalog": true, "contact": "https://github.com/...", "sources": {"cardmarket": true, "tcgcsv": true, "ecb": true, "ygoprodeck": true, "yugipedia": true, "konami": true}, "thin_prices_after_days": 0}}
```

`OPENYUGI_AUTO_UPDATES=off` in the environment stops every job, also "run now" (409 with the reason), for example for a
second copy of the app. Pages that a user asks for (a deck, a price page) are still fetched. With
`"enabled": false` in the settings, "run now" still works.

`catalog`: the two jobs for the card database. Without it, prices still come, and the card database only changes when you
ask for it.

`thin_prices_after_days`: see "Space" in [Prices.md](Prices.md).

When the app stops, waiting edits are saved first. Then the running job gets a stop signal and ends at its next safe
point: no file is half written, and the job starts again after the next start.

## API

`GET /api/v1/updates` (status), `PATCH /api/v1/updates` (switches, admin), `POST /api/v1/updates/run` (admin),
`GET /api/v1/updates/prices` (collected days, gaps, space used, newest rate).

The card database: `GET /api/v1/updates/catalog` (summary), `GET` and `POST /updates/catalog/questions` (open questions and
their answers), `GET /updates/catalog/left-out` (what was neither taken over nor asked about, with the reason: not
released yet, not confirmed, an own change that stays, no real rarity), `GET /updates/catalog/announced`, `GET /updates/catalog/doubts` (codes whose rarities may be
incomplete), `GET /updates/catalog/runs`, `GET /updates/catalog/runs/{id}` (what
changed) and `POST /updates/catalog/runs/{id}/undo`. Corrections of existing entries: `GET /updates/catalog/repair`
(last result and grouped questions), `POST /updates/catalog/repair` (repair now), `POST /updates/catalog/repair/answers`, `GET /updates/catalog/repairs[/{id}]` and
`POST /updates/catalog/repairs/{id}/undo`. Every answer has an
`undo_id`; `POST /updates/catalog/answers/{undo_id}/undo` opens its questions again and takes back what the answer
changed. Cards that were changed since stay and are counted (`kept`). Answers and undo need `admin`. An answer given while the catalog is being
checked has `waiting`; with `soon` a further check follows at once and carries out the waiting answers one after the other.
See `/api/docs`.

Ban lists: `GET /updates/ban-lists` (what was changed, and refused lists), `GET /updates/ban-lists/{id}` (card by card),
`POST /updates/ban-lists/{id}/undo` and `POST /updates/ban-lists/{id}/take-over` for a refused one (admin).

## Exchange rates

Whatever is entered in another currency gets the rate of its day: purchases, sales, fees, sealed products and imports,
in the pages, the API and for agents. On weekends and holidays, or while nothing newer can be fetched (up to 31 days),
the last rate before counts, and the answer names its day.

- **By hand**: Updates > Exchange rates, or `PUT /exchange-rates/USD/2026-10-02 {"per_eur": "1.08"}`, also for a currency the
  European Central Bank does not have; such a rate counts for up to 31 days. A rate by hand wins and no download changes
  it. `DELETE` uses that of the bank again. They are in `data/prices/rates-by-hand.json`.
- **For one order only**: enter the rate in the order (`fx_rate`, euro for one unit, with `"fx_source": "typed"`). It stays,
  whatever changes in the list, until its currency changes or somebody empties the field (`"fx_rate": null`).
- **A corrected day or currency** takes the rate of the new one, unless a rate was typed for the order. A program that does
  not send `fx_source` and only sends back the rate it was given gets the same: a rate equal to the stored one is not
  taken for a typed one. Left out of a correction, a typed rate stays.
- **A new rate counts at once**, however far it is from the one before. Only what is no number above 0 is left out; then the
  last rate goes on counting for up to 7 days. The next file corrects a day that the bank corrected.
- A saved order keeps its rate. After a change of the list the page offers to use the new rate for the orders of that
  day (`POST /exchange-rates/USD/2026-10-02/entries`), as one step with one undo.
- Orders without a rate, saved by an earlier version, get that of their day after the next download: one operation, in the
  history, with one undo. Those that have a rate are not touched. After an undo they are not filled in again.

## Files

One file per source and day, one list per value; position *n* of every list is the same product:

```json
{"schema_version": 1, "source": "cardmarket", "date": "2026-01-31", "currency": "EUR", "published_at": "...",
 "fetched_at": "...", "columns": {"product": [1, 2], "low": [0.5, null], "trend": [0.75, 2.0]}}
```

`null` means "no price published". The exchange rates come from the European Central Bank (source: ECB), which allows
free use as long as they are not altered and the source is named. They are reference rates for information, not what
a bank or PayPal charged. `data/sources/` holds the last download of each file and the status; it can be deleted at any time and
is not part of a backup. `data/prices/` is part of it. Restoring a backup keeps the price days, exchange rates (also those by hand; where both have one, the present one), collection totals
and stated product links recorded since, and still remembers which sites refused the app.
