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

Cardmarket's files name the card but not the rarity. If a card has as many products as rarities in a set, the app works
out which is which. It does so from product numbers and prices; Cardmarket does not document any of it.

1. **An order for the whole set, if it has one.** In many sets the product numbers of all cards follow the same order of
   rarities, but it differs from set to set, and in some sets there is none: the lower product number is then not the
   lower V number. So a number alone proves nothing. The prices of all cards together show whether there is an order and
   which one: a rarity that is dearer in the US is dearer at Cardmarket too. For two rarities it counts as known if at
   least 95 % of the clear cases agree and there are enough of them, or if the many small differences add up to a clear
   sign and at most one card, or 5 %, speaks against it.
2. **A stated version** decides what the prices leave open, for example two rarities that cost the same: a typed-in page
   address that names number and rarity (`...-V2-Ultra-Rare`), or a product that a person kept for one card. It says
   something only about rarities that its own card has. One card alone counts for itself. Two rarities are settled for
   the whole set when two different cards show the same order, the second one by a statement or by clear prices, and no
   card shows another one. If statements contradict each other, the window with the versions says so. An assistant's
   choice counts only for its own printing, and so does a product that came from another rarity or card with a correction
   of the card database (`moved` in `recorded_links.json`). That one also yields to a proven link. Keeping it again makes
   it a statement like any other.
3. **No order, no conclusion.** If very clear prices show another order for more than one card in twenty, only the prices
   of a card itself, or what was stated for it, count in that set. V numbers in typed-in addresses are not used there.
4. **Exceptions stay out.** Known ones are versions that were added later, a second artwork, and products that are no
   version of the set. A card gets nothing from its set if its own prices say otherwise, if one of its products was
   added to the list at another place than those of the other cards, or if TCGplayer has other rarities for its number.
   Its own clear prices prove a version only if a second card of the set shows the same order and none another one. But
   if each version costs at least three times as much as the next cheaper one, on both markets, and 1 or more, that
   counts even against the order of the set.
5. **A Short Print is a Common**, only printed less often. If a card has two products for these two, one is another
   print, and it stays open.
6. **A proof stays until something contradicts it.** Prices move every week, and a set near a limit would be certain
   one week and open the next. What its order proved last time stays proven while the order is still the same, the set
   still has one, and nothing about the card speaks against it. It is given up when a stated version of that set is taken
   back, and when the rules change.

What cannot be proven stays open: the app shows the **range of the versions it can still be** (often two instead of
seven), counts the **lowest**, and says "version not confirmed". The possible versions are listed by product number. One
is only called the likeliest if the prices of its own set lean clearly to one side, though not enough for a proof.
More products than rarities (old sets with several prints, two artworks under one number) always stay open. On one real
catalog 65 % of the printings had exactly one product, 16 % were proven this way, 16 % stayed open and 3 % had no
product. Compared with versions that people had read from Cardmarket's own pages, none of the proven links was wrong. Of
clear price differences that had been held back, 1 in 56 pointed the other way on average, more in Battle Packs, Speed
Duel and Hidden Arsenal than in other sets. That includes real differences between the two markets.

If a link changes, the chart of the printing shows the history of the right product, also for the past, because charts
are calculated from the prices by product. Recorded prices stay with the printing. The totals of past days are never
calculated again, so the value of a collection can make a step on the day of such a change.

You or an assistant can state the right product with `PUT /api/v1/prices/links`. It counts more than every estimate, is
in the history, and `DELETE` takes it back. `POST /prices/links/undo` brings the one before back exactly as it was: the
server keeps the last few of each printing (`before` in `recorded_links.json`). `chosen: true` says that somebody chose
the product for this very printing. Without it, a product that came with a correction keeps its mark (`moved`). If such
a product yields to a certain one, the window names the certain one and says that the other is not used.

The card page links to the printing at Cardmarket. A page typed in for the printing (`cardmarket_url`) comes first, then
its one certain product. If it is not certain, the page offers the possible versions with their prices, and the right one
can be kept, which is the same as `PUT /prices/links`. After that the app says whether the choice counts for
this card only or for how many other cards of the set too. Without any product it is a search for the name. The app
itself never opens these addresses. They are made in one place, `src/services/market_links.py`.

For a certain product the link is its normal page, `.../Singles/<set>/<card>` or `.../<card>-V2-Ultra-Rare`, made from
Cardmarket's own name of the card (`page_paths`). An address that does not exist would lead nowhere, so it is only made
where the form is known: the set is called the same in a typed-in address or on its sealed products, the name has no
unusual signs, and with several versions the set is a newer one and the rarity one that was seen in an address.
The V number is the place of the product, so it is only used where the product numbers of the set follow one order.
Everything else uses the address with the product number, which always fits but may ask for a check first. So do the
versions of a printing that is still open: their normal address contains the rarity, which is just what is not certain.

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
| `GET`, `PUT`, `DELETE /prices/links`, `POST /prices/links/undo` | The products behind an item, and its page at Cardmarket |
| `GET /prices/current`, `/prices/current/{version}` | Today's values of the whole catalog in one file, in whole cents |
| `GET /collections/{file}/value-history` | One total per day: copies, value, lowest and highest possible value, copies without a price, and the value by mark (`kinds`) and by state. `open_versions`: the copies of today without a proven version |

The total of a day counts each copy as the printing of the card database that it is, as Money and the collection do. A printing that only a collection has is priced by card, code and rarity, in the collection as in Money; `GET /app/prices` names these prices under `unlisted`. A price stated for exactly the printing of a copy comes before a guess: where the card database's printing has no sure value, such a copy counts with what was recorded under its own id. Days that are recorded stay as they are; they are never calculated again. A range over a whole collection says little, so Profit and loss names the cards whose version is open instead: each counts with the cheapest one.

An item is `card:<card id>/<variant id>` or `sealed:cm-<Cardmarket product number>`.

The total of a day is written after the prices came in, and again when a collection changes on the same day (at most
once an hour). After that day it never changes. A copy with only a cheapest offer counts with it, as an uncertain one, as
in the lists; the file keeps these offers apart (`unpriced_offers`). Days on which the app did not run are missing. The totals of a deleted
collection are kept in the file under `closed` and never mix with a new collection of the same name.

`collection_totals.json` and `recorded_links.json` cannot be built again. If one of them cannot be read, nothing is
written to it: calls that need it answer 503, the job shows the reason, and a damaged file is also copied aside.

## Sealed products of a set

The values job also works out which of Cardmarket's sealed products belong to which set (`src/services/set_products.py`,
kept in `product_links.json.gz`; earlier versions have a `links.json.gz` of their own). A wrong product under a set is worse than a missing one, so a part of a name is never enough:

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
| `series/` (the same prices by product, for charts), `product_links.json.gz`, `current.json.gz` | yes, from the ones above; `series/` only while no daily files were removed |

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
