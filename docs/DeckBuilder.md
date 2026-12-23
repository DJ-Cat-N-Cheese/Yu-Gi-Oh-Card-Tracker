# Decks

![All decks](images/decks.jpg)

**Decks** lists your decks with their key cards, whether they are allowed, and how much of each you own. Folders with colours,
favourites and tags keep them in order. **Import** reads `.ydk` files and links to decks on ygoprodeck.com.

## Build a deck

![A deck](images/deck.jpg)

- Search on the left, and press plus to put a card into the deck. **Side** puts it into the Side Deck. Extra Deck monsters go
  to the Extra Deck by themselves.
- Drag cards from one part of the deck to another.
- Cards you do not have enough of are paler and say how many you have of how many the deck needs, such as **1/3**.
- Rest the mouse on a card to read its text. You can move the mouse into that summary to scroll or copy from it.
- Everything is saved as you go. The arrows at the top undo and redo.
- **Rules** sets a ban list. Without one, the deck says "not checked".

The tabs:

- **Test hand**: five cards, shuffled anew each time, how many monsters, spells, traps and hand traps are among them, and the chances to open well.
- **Pull list**: where in your storages the cards are, to tick off or to print.
- **Stats**: levels, attack, types and more.
- **Suggestions**: what your [assistant](MCP.md) proposes. You decide what is taken.

The menu with the three dots exports the deck or only the missing cards: `.ydk`, CSV, JSON or a Cardmarket wants list.

Before a tournament, please check the official ban list yourself.

## Playtest

![Playtest](images/playtest.jpg)

Play a deck alone or against another one of yours. Click a card for its actions, or drag it. The game does not know the
rules of the cards; it is a table, not a referee. A game ends after a day without a move, and when OpenYuGi starts again.
Your decks are never changed by it.

## Files

- Decks are `.ydk` files in `data/decks/`. EDOPro, YGOOmega and others can read them.
- A new, renamed or imported deck never replaces another one. If the name is taken, you are asked or it gets the next free number.
- Notes, tags, favourites and folder colours are in `data/decks/.deck_library.json`.

## Deck summary (API)
`GET /api/v1/decks/{name}/summary` (and `GET /api/v1/decks?summary=true` for all decks) says what a deck consists of, whether it is allowed and what of it you own. The rules, in `src/services/deck_summary.py` and `deck_rules.py`:

- **Alternate artworks count as their card** for limits, points, owned and missing copies.
- **Allowed has three states**: `legal`, `not_legal`, and `not_checked` if no ban list was chosen or a card is not in the catalog. Wrong sections, sizes and more than three copies are named without a list too.
- **Ban list**: a deck can have its own, either one file (`TCG_2026-10-19`) or a family (`TCG`), which always means its newest list. A points list (Genesys) allows no Link and no Pendulum monsters.
- **Archetypes** come from the catalog, one per card, counted in the Main and Extra Deck. The main archetype has at least 4 copies.
- **Key cards**: the chosen cover, the main archetype, the Extra Deck, then the rest, each by copies.
- **Hand traps** (`hand_traps`, `src/services/hand_traps.py`) are the cards of the Main Deck that you can use from the hand in the opponent's turn to answer or disturb what the opponent does. Cards that only summon themselves, search or help your own field do not count. More ATK counts only if the text ties it to a battle. The English card text decides, so new cards are recognised with the catalog, and a corrected text counts at once. The few cards whose text does not tell are listed there with a reason.
- **Prices**: the cheapest printing of each card in EUR. Copies without a known price are counted as `unpriced`, never as 0. `general` says that the sum contains prices known only for a card, not for a printing; it is then shown as "from".
- **Automatic text**: at most two sentences built from the numbers. Your own notes are never changed by it.
