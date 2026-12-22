import { useQuery } from "@tanstack/react-query";

import { cardAddress } from "../../data/addresses";
import { manifestQuery, textsQuery } from "../../data/catalog";
import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { MenuButton } from "../../ui/Menu";
import { type CardAction, cardActions } from "./actions";
import { CardFace } from "./CardFace";
import { type Card, nameOf, strengthOf } from "./duel";

interface CardPanelProps {
  card: Card;
  library: Library | undefined;
  onAction: (action: CardAction, card: Card) => void;
  /** A material under it was pressed. */
  onCard: (card: Card) => void;
  /** Only looked at with the mouse; it is not the one that is chosen. */
  looking?: boolean;
  /** In a window every action stands there; beside the board the two likeliest, and the others in a menu. */
  all?: boolean;
}

export function CardPanel({ card, library, onAction, onCard, looking = false, all = false }: CardPanelProps) {
  const position = card.card_id === null ? undefined : library?.cardOf.get(card.card_id);
  const version = useQuery(manifestQuery).data?.catalog.version;
  const texts = useQuery({ ...textsQuery(version ?? ""), enabled: version !== undefined && position !== undefined }).data;
  const facts = library && position !== undefined ? library.cards : undefined;
  const line = facts ? [facts.race[position!], facts.type[position!], facts.attribute[position!], facts.level[position!] ? `Level ${facts.level[position!]}` : "", facts.link[position!] ? `Link ${facts.link[position!]}` : "", facts.scale[position!] === null ? "" : `Scale ${facts.scale[position!]}`] : [card.kind === "token" ? "Token" : ""];
  const strength = strengthOf(card);
  const actions = cardActions(card);
  const shown = all ? actions : actions.slice(0, 2);
  const text = position === undefined ? undefined : texts?.text[position];
  return (
    <div className={all ? "playtest-panel playtest-panel--all" : "playtest-panel"}>
      <CardFace card={card} peek large />
      <div>
        {!all && <h2>{nameOf(card)}</h2>}
        <p className="small">{[line.filter(Boolean).join(", "), strength].filter(Boolean).join(". ")}{card.face_down && card.name !== null && <> <b>Face-down</b></>}</p>
        {Object.entries(card.counters).map(([kind, count]) => <p key={kind} className="small">{count} {kind === "generic" ? "" : `${kind} `}{count === 1 ? "counter" : "counters"}</p>)}
        {looking ? <p className="small">Click it for its actions.</p> : (
          <div className="playtest-do">
            {shown.map((action) => <Button key={action.label} small onClick={() => onAction(action, card)}>{action.label}</Button>)}
            {actions.length > shown.length && <MenuButton label={`More for ${nameOf(card)}`} entries={actions.slice(shown.length).map((action) => ({ label: action.label, onSelect: () => onAction(action, card) }))} />}
          </div>
        )}
      </div>
      {card.materials.length > 0 && (
        <div className="playtest-materials">
          <h3>Material below it</h3>
          <ul>{card.materials.map((material) => <li key={material.id}><button type="button" onClick={() => onCard(material)} aria-label={nameOf(material)} data-tip={nameOf(material)}><CardFace card={material} /></button></li>)}</ul>
        </div>
      )}
      {text && <p className="playtest-text">{text}</p>}
      {all && facts && <Link className="playtest-link" to={cardAddress(facts.id[position!]!)}>Card page<Icon name="forward" /></Link>}
    </div>
  );
}
