# Deck Builder

The Deck Builder allows you to construct decks using cards from your collection or the entire database.

![Deck Builder](images/deck_builder.png)

## 1. Building a Deck
- **Card Pool**: The left panel shows available cards. You can filter this list just like the Collection view.
- **Drag & Drop**: Drag cards from the pool to the Main, Extra, or Side deck areas.
- **Right Click**: Right-click a card in the pool to quickly add it to the Main Deck.

## 2. Features
- **Banlist Validation**: The border of cards will change color (Red/Orange) if they are forbidden or limited in the current format.
- **Owned Count**: The green badge on cards indicates how many copies you actually own.
- **Stats**: The header displays the count of Monsters, Spells, and Traps in your deck.

## 3. Saving & Exporting
- **Save**: Decks are saved as `.ydk` files in `data/decks/`.
- **Nothing is replaced**: A new deck, *Save Deck As* and an import never overwrite a deck. If the name of an imported deck is taken, it gets the next free number, for example `Blue (2)`, and a message says so.
- **Notes, tags, favorites and folder colors** are kept in `data/decks/.deck_library.json` and move along with a deck. If that file is damaged, the page says so and the damaged file is kept next to it.
- **Export**: These files are compatible with standard simulators like EDOPro and YGOOmega.

## 4. Deck summary
`GET /api/v1/decks/{name}/summary` (and `GET /api/v1/decks?summary=true` for all decks) says what a deck consists of, whether it is allowed and what of it you own. The rules, in `src/services/deck_summary.py` and `deck_rules.py`:

- **Alternate artworks count as their card** for limits, points, owned and missing copies.
- **Allowed has three states**: `legal`, `not_legal`, and `not_checked` if no ban list was chosen or a card is not in the catalog. Wrong sections, sizes and more than three copies are named without a list too.
- **Ban list**: a deck can have its own, either one file (`TCG_2026-10-19`) or a family (`TCG`), which always means its newest list. A points list (Genesys) allows no Link and no Pendulum monsters.
- **Archetypes** come from the catalog, one per card, counted in the Main and Extra Deck. The main archetype has at least 4 copies.
- **Key cards**: the chosen cover, the main archetype, the Extra Deck, then the rest, each by copies.
- **Prices**: the cheapest printing of each card in EUR. Copies without a known price are counted as `unpriced`, never as 0. `general` says that the sum contains prices known only for a card, not for a printing; it is then shown as "from".
- **Automatic text**: at most two sentences built from the numbers. Your own notes are never changed by it.
