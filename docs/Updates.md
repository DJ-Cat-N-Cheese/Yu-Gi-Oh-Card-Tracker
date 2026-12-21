# Automatic updates

The app fetches public data by itself, in the background, one job at a time. Nothing has to be started by
hand. Old data stays in use whenever a download fails.

| Job | Source | When | Where |
| --- | --- | --- | --- |
| Cardmarket prices (EUR) | Cardmarket's public price guide and product files | Once a night: from about 04:00 German time, then hourly until the new file is there | `data/prices/raw/cardmarket/<date>.json.gz` |
| Exchange rates | European Central Bank, last 90 days | Daily | `data/prices/rates.json` |
| TCGplayer prices (USD) | TCGCSV, one small file per set | Checked every 6 hours, fetched once a day | `data/prices/raw/tcgplayer/<date>.json.gz` |

After a start the app waits one to five minutes and then catches up on everything that is overdue. Prices are
collected for **all** products, owned or not, so that a card bought later has its history. A Cardmarket day
that was missed cannot be fetched again: the files only exist for one day.

## Rules

- **Sanity checks.** A download with more than 5 % fewer entries than the last good one, without prices or in an
  unknown format is refused. A refused Cardmarket price guide is kept in `data/prices/raw/refused/`.
- **Politeness.** Requests carry the app's name and the repository address (`contact`, configurable), never a
  browser's name. There is a pause between requests and unchanged files are not downloaded again. After an error the
  source is left alone for 15 minutes, doubling up to 6 hours (1 hour without a connection), and for a day after a
  refusal.
- **One process per data folder.** A second app on the same folder waits (`data/sources/updates.lock`, shown as
  `other_process`) and finds the work done. If the first one crashed, the second takes over after three minutes.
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

`OPENYUGI_AUTO_UPDATES=off` in the environment switches everything off, for example for a second copy of the app.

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
is not part of a backup. `data/prices/` is part of it.
