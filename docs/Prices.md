# What a card is worth

One rule gives one value for every printing and every sealed product. All screens and the totals use it.
How the prices get here is described in [Updates.md](Updates.md).

## The value

- **Europe counts.** The value is Cardmarket's trend in euro. It is checked against Cardmarket's averages, the lowest
  offer, the US price and, for a case, the price of its boxes. When the trend is clearly an accident, the average takes
  its place.
- **The US price only checks or fills a gap.** For the same card the two markets differ by a typical factor of 1.4, so
  an average of both would describe neither. Without a European price the US price is converted and marked so.
- **An offer is not a value.** If a product is offered but was not sold, the app shows the lowest offer as an offer.
- **Unknown stays unknown.** No price is never shown or added up as 0.
- **Prices older than 7 days** are not used. A price that you or an assistant recorded is used for 30 days, but only
  where the market gives no sure value.

`state` says how sure it is: `normal`, `medium`, `low`, `converted`, `offer_only`, `none`. The rule has a version
(`rule`, now `combined-3`), so a value that was stored earlier can be explained later. The numbers in the rule are in
`src/services/price_rule.py`.

A list, a deck or a chart shows a printing without any of these at the general Cardmarket price of its card, if the
catalog has one (state `card`, "from €0.15"). It belongs to the cheapest printing, so it is never part of what a
collection is worth; those copies count as "without a price". Amounts in dollars, such as the catalog's `set_price`, are
never used as euros. The old pages did that, so the value of a collection can be lower after the update.

`marks` says how the value came about. No mark: it is the European price of exactly this printing.

| Mark | Meaning |
| --- | --- |
| `unconfirmed` | It is not proven which version the prices belong to; the lowest one counts |
| `proven_by_price` | The version was concluded from the prices |
| `other_language` | Price of the printing with the same number in another language |
| `link_by_hand`, `link_by_agent` | You or an assistant stated the product |
| `price_by_hand`, `price_by_agent` | You or an assistant recorded the price. An assistant's price is always `low` |
| `converted` | No European price; the American one, converted |
| `from_contents` | A case, calculated from its boxes |
| `far_from_reference` | More than a factor of 3 away from the American price or the contents |

**Condition and edition are ignored.** The value is that of the product as a whole, mostly near mint; a played copy is
worth less and a first edition often more.

## Which product is which printing

Cardmarket's files name the card but not the rarity. If a card has several versions in a set, the app works out from the
prices which is which, and only accepts that when they prove it. Otherwise it shows the **range of all versions**, counts
the **lowest**, and says "version not confirmed". On one real catalog about two thirds of the printings had exactly one
product, 13 % were proven by price, 18 % stayed open and 5 % had no product. Of the links proven by price, about 1 in
75 was wrong in a test with prices held back, mostly in Battle Packs and Speed Duel sets.

You or an assistant can state the right product with `PUT /api/v1/prices/links`. It counts more than every estimate, is
in the history, and `DELETE` takes it back.

The card page links to the printing at Cardmarket. A page typed in for the printing (`cardmarket_url`) comes first, then
its one certain product. If it is not certain, the page offers the possible versions with their prices, and the right one
can be kept, which is the same as `PUT /prices/links`. Without any product it is a search for name and code. The app
itself never opens these addresses. They are made in one place, `src/services/market_links.py`.

German, French and other printings use the price of the printing with the same number. Cardmarket has no price per
language, and one page for all languages of a European print, so `-DE003` and `-G003` lead to the page of `-EN003`. An old
code without letters (North America), `-AE` (Asia), `-KR` and `-JP` are other prints: they take over the price if nothing
better is known, but such a page is only offered to look at (`same_print` in `src/services/art_sources.py`).

## Where it is shown

Lists, decks and charts take their price from `updates.shown_prices` (`src/services/shown_price.py`), so they never
disagree with the page of a card. As long as no market prices were collected, and for a printing that is newer than the
last calculation, it gives the recorded price. A deck counts the cheapest printing that has a value; a mere offer counts
only if no printing has one.

## API

| Call | Answer |
| --- | --- |
| `GET /prices/value?item=&day=` | One value with range, state, sources and notes |
| `GET /prices/history?item=&from=&to=&max_points=` | The chart: combined line, averages before the first day, US prices in dollars and converted, recorded prices. Days without a price are left out, never filled in |
| `GET`, `PUT`, `DELETE /prices/links` | The products behind an item, and its page at Cardmarket |
| `GET /prices/current`, `/prices/current/{version}` | Today's values of the whole catalog in one file, in whole cents |
| `GET /collections/{file}/value-history` | One total per day: copies, value, lowest and highest possible value, copies without a price, and the value by mark (`kinds`) and by state |

An item is `card:<card id>/<variant id>` or `sealed:cm-<Cardmarket product number>`.

The total of a day is written after the prices came in, and again when a collection changes on the same day (at most
once an hour). After that day it never changes. A copy with only a cheapest offer counts with it, as an uncertain one, as
in the lists; the file keeps these offers apart (`unpriced_offers`). Days on which the app did not run are missing. The totals of a deleted
collection are kept in the file under `closed` and never mix with a new collection of the same name.

`collection_totals.json` and `recorded_links.json` cannot be built again. If one of them cannot be read, nothing is
written to it: calls that need it answer 503, the job shows the reason, and a damaged file is also copied aside.

## Sealed products of a set

The values job also works out which of Cardmarket's sealed products belong to which set (`src/services/set_products.py`,
kept in `links.json.gz`). A wrong product under a set is worse than a missing one, so a part of a name is never enough:

- **By name:** all words of the product's name, without those of the packaging ("Booster Box", "Case"), are the name of
  exactly one set, and the cards that Cardmarket files with it do not contradict.
- **By cards:** those cards belong to one set only, and the names agree or at least 15 cards are the same.

A product of "Alpha Set: Special Edition" is also shown under "Alpha Set" if both have the same code. Asian editions,
opened products, value boxes, tickets and lots are left out.

The names are part of the catalog the browser keeps, so the page of a set can lay the products out at once. Their prices
follow in an answer of their own.

## Files in `data/prices/`

| File | Can be built again |
| --- | --- |
| `raw/` (one file per day) | no, a missed day is gone |
| `collection_totals.json` | no |
| `recorded_links.json` | no, somebody stated them |
| `rates.json` | the last 90 days |
| `series/` (the same prices by product, for charts), `links.json.gz`, `current.json.gz` | yes, from the ones above; `series/` only while no daily files were removed |

### Space

About 1.5 MB of daily files a day (0.55 GB a year) and up to 0.35 GB a year for the charts. `GET /api/v1/updates/prices`
shows what is used, what removing files would free (`thinning.frees_bytes`) and what would be lost.

All daily files are kept unless you set `thin_prices_after_days` (at least 90). Then the job "Remove old daily price
files" goes through the months that are older and keeps one file of each month. A file is removed only after every price
in it was read back from `series/` and found equal. What is lost: the columns no chart uses (Cardmarket: foil prices and
the average of one day; TCGplayer: middle, highest and direct price) and the possibility to build those months again if
`series/` is damaged.

A backup contains the daily files, the rates, the totals, the stated links and those months of `series/` that cannot be
built again. Links and current values are built after a restore. Restoring keeps what was recorded since: daily files,
rates, thinned months and totals by day (for the same day the backup counts), and of two stated links for one printing the
later one. The report of the restore lists the links that differ from the backup as `kept_links`.

All of it stays in your installation. Do not publish it.
