# Automatic updates

The app fetches public data by itself, in the background, one job at a time. Nothing has to be started by
hand. Old data stays in use whenever a download fails.

| Job | Source | When | Where |
| --- | --- | --- | --- |
| Cardmarket prices (EUR) | Cardmarket's public price guide and product files | Once a night: between 04:00 and 04:45 German time (each installation has its own minute), then hourly until the new file is there. The two product lists only together with a new price file | `data/prices/raw/cardmarket/<date>.json.gz` |
| Exchange rates | European Central Bank, last 90 days | Daily | `data/prices/rates.json` |
| TCGplayer prices (USD) | TCGCSV, one small file per set | Checked every 6 hours, fetched once a day | `data/prices/raw/tcgplayer/<date>.json.gz` |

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
- **Politeness.** Requests carry the app's name and the repository address (`contact`, configurable), never a
  browser's name. There is a pause between requests and unchanged files are not downloaded again. After an error the
  source is left alone for 15 minutes, doubling up to 6 hours (1 hour without a connection), and for a day after a
  refusal. A refusal therefore costs that day's Cardmarket prices, even if it was a short one. An app that dies during a
  job counts as a failure too, and a finished download is not fetched again after a crash.
- **One process per data folder.** A second app on the same folder waits (`data/sources/updates.lock`, shown as
  `other_process`) and finds the work done. If the first one crashed, the second takes over after three minutes. An app
  that cannot write to the folder for 90 seconds stops its job.
  `GET /api/v1/updates` still answers then and names the reason in `problem`.
- **Pages fetched on request** (a deck from YGOPRODeck, ban lists, a price page) use the same honest name. A site that
  refuses it is not asked again for a day, and the app says so.
- **Currencies are never mixed.** Every file has one currency. Rates are kept by day; for a weekend the last rate
  before it is used, but none older than 7 days.
- **Privacy.** Cardmarket's data is for this installation only. Do not publish `data/prices/` or `data/sources/`.
- **History.** Each collected day is one entry in the audit log, by the actor "automatic updates".

## Switches

`config.json`, or `PATCH /api/v1/updates`:

```json
{"updates": {"enabled": true, "contact": "https://github.com/...", "sources": {"cardmarket": true, "tcgcsv": true, "ecb": true}}}
```

`OPENYUGI_AUTO_UPDATES=off` in the environment stops every job, also "run now" (409 with the reason), for example for a
second copy of the app. Pages that a user asks for (a ban list, a deck, a price page) are still fetched. With
`"enabled": false` in the settings, "run now" still works.

## API

`GET /api/v1/updates` (status), `PATCH /api/v1/updates` (switches, admin), `POST /api/v1/updates/run` (admin),
`GET /api/v1/updates/prices` (collected days, gaps, newest rate). See `/api/docs`.

## Files

One file per source and day, one list per value; position *n* of every list is the same product:

```json
{"schema_version": 1, "source": "cardmarket", "date": "2026-01-31", "currency": "EUR", "published_at": "...",
 "fetched_at": "...", "columns": {"product": [1, 2], "low": [0.5, null], "trend": [0.75, 2.0]}}
```

`null` means "no price published". The exchange rates come from the European Central Bank, which publishes them free
of charge. `data/sources/` holds the last download of each file and the status; it can be deleted at any time and
is not part of a backup. `data/prices/` is part of it. Restoring a backup keeps the price days and rates recorded since,
and still remembers which sites refused the app.
