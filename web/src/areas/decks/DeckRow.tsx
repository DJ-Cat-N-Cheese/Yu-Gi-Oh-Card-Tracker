import { cardAddress, cardPicture } from "../../data/addresses";
import { money } from "../../data/money";
import { Tick } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { ButtonLink } from "../../ui/Button";
import { changedDay, deckAddress, folderName, type Summary } from "./data";
import type { DeckItem } from "./deckList";
import { verdict } from "./rules";

export interface DeckRowProps {
  deck: DeckItem;
  tiles: boolean;
  select: { checked: boolean; onChange: (checked: boolean) => void } | undefined;
  entries: MenuEntry[];
  onFavorite: () => void;
  onTag: (tag: string) => void;
}

/** One deck: what it is, what is in it, whether it is allowed, and what is missing. */
export function DeckRow({ deck, tiles, select, entries, onFavorite, onTag }: DeckRowProps) {
  const { display_name: name, summary, favorite, tags } = deck;
  const place = `${folderName(deck.folder)}, changed ${changedDay(deck.updated_at)}`;
  return (
    <li className={["decks-deck", tiles && "decks-deck--tile", select && "decks-deck--selecting", select?.checked && "decks-deck--on"].filter(Boolean).join(" ")}>
      <Cover id={deck.cover_card_id} name={name} />
      <div className="decks-deck-what">
        <span className="decks-deck-name">
          {select ? <><Tick name={name} checked={select.checked} onChange={select.onChange} /><b className="decks-deck-link">{name}</b></> : <Link className="decks-deck-link" to={deckAddress(deck)}>{name}</Link>}
          <button type="button" className="decks-deck-star" aria-label={`Favourite: ${name}`} aria-pressed={favorite} data-tip={favorite ? "Remove from favourites" : "Add to favourites"} onClick={onFavorite}><Icon name={STAR} /></button>
        </span>
        <span className="decks-deck-counts" data-tip="Main, Extra and Side Deck">
          <Icon name="decks" /><span className="sr">Main, Extra and Side Deck: </span>{deck.main_count} / {deck.extra_count} / {deck.side_count}
        </span>
        <small>{place}</small>
        {((tags?.length ?? 0) > 0 || deck.format_label) && (
          <span className="decks-deck-tags">
            {deck.format_label && <span className="decks-deck-format">{deck.format_label}</span>}
            {tags?.map((tag) => <button key={tag} type="button" data-tip="Show decks with this tag" onClick={() => onTag(tag)}>{tag}</button>)}
          </span>
        )}
      </div>
      {summary ? <About deck={deck} summary={summary} tiles={tiles} /> : (
        <p className="decks-deck-broken"><Icon name="warning" />{deck.unreadable ?? "This deck cannot be read"}. Its file is unchanged.</p>
      )}
      {!select && (
        <div className="decks-deck-do">
          <ButtonLink small to={`/playtest?deck=${encodeURIComponent(deck.folder === "main" ? deck.filename : `${deck.folder}/${deck.filename}`)}`} aria-label={`Play ${name}`}><Icon name="play" />Play</ButtonLink>
          <MenuButton label={`More for ${name}`} entries={entries} />
        </div>
      )}
    </li>
  );
}

export const STAR = "M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.9-5.2-2.8-5.2 2.8 1-5.9-4.3-4.1 5.9-.8z";

/** Its card, or two letters while there is none. */
export function Cover({ id, name }: { id: number | null | undefined; name: string }) {
  const letters = name.split(/\s+/).map((word) => word[0]).join("").slice(0, 2).toUpperCase();
  return (
    <span className="decks-deck-cover" aria-hidden="true">
      {letters}
      {id !== null && id !== undefined && <img src={cardPicture(id)} alt="" loading="lazy" onError={(event) => { event.currentTarget.hidden = true; }} />}
    </span>
  );
}

function About({ deck, summary, tiles }: { deck: DeckItem; summary: Summary; tiles: boolean }) {
  const { archetypes, main_archetype: main, automatic_text: automatic, key_cards: keys, owned, missing_cost: cost } = summary;
  const rules = verdict(summary.legality);
  const costs = cost && cost.amount !== null ? money(Number(cost.amount), cost.currency) : undefined;
  return (
    <>
      {!tiles && (
        <div className="decks-deck-in">
          <b>{main ? archetypes.slice(0, 2).map(({ name, copies }) => `${name} ${copies}`).join(", ") : deck.main_count > 0 ? "No main archetype" : "Empty"}</b>
          <Kinds counts={summary.counts} />
          {deck.notes ? <p><b>Your note:</b> {deck.notes}</p> : automatic && <p>{automatic} <span className="decks-deck-auto" data-tip="Counted from the cards">automatic</span></p>}
        </div>
      )}
      {!tiles && (
        <ul className="decks-deck-keys" aria-label="Key cards">
          {keys.map(({ card_id: id, image_id: image, name }) => (
            <li key={image}><Link to={cardAddress(id)} aria-label={name ?? `Card ${id}`} data-tip={name ?? `Card ${id}`}><img src={cardPicture(image)} alt="" loading="lazy" /></Link></li>
          ))}
        </ul>
      )}
      <div className="decks-deck-rules">
        <span>{rules.list}</span>
        <small className={`decks-deck-verdict decks-deck-verdict--${rules.kind}`} data-tip={rules.why}>
          {rules.kind !== "open" && <Icon name={rules.kind === "good" ? "check" : "warning"} />}{rules.text}
          {rules.why && <span className="sr">. {rules.why}</span>}
        </small>
      </div>
      {owned && (
        <div className="decks-deck-own">
          <span className="decks-deck-share" aria-hidden="true"><span style={{ width: `${(owned.share ?? 0) * 100}%` }} /></span>
          <span><Icon name="copies" /><span className="sr">Owned: </span><b>{owned.owned}</b> / {owned.needed}</span>
          <small>{owned.missing === 0 ? (owned.needed > 0 ? "Complete" : "") : `${owned.missing} missing${costs ? `, ${costs}` : ""}`}</small>
        </div>
      )}
    </>
  );
}

const KINDS = [["monsters", "monsters"], ["spells", "spells"], ["traps", "traps"]] as const;

/** Monsters, spells and traps of the Main Deck, as a bar and as numbers. */
export function Kinds({ counts }: { counts: Summary["counts"] }) {
  const all = KINDS.map(([key, word]) => ({ key, word, number: counts[key] }));
  return (
    <span className="decks-deck-kinds">
      <span className="decks-deck-bar" aria-hidden="true">{all.map(({ key, number }) => number > 0 && <span key={key} className={`decks-deck-kind--${key}`} style={{ flexGrow: number }} />)}</span>
      {all.map(({ key, word, number }) => <span key={key} data-tip={word} className="decks-deck-kind"><i className={`decks-deck-kind--${key}`} aria-hidden="true" />{number}<span className="sr"> {word}</span></span>)}
    </span>
  );
}
