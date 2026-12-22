import { cardPicture } from "../../data/addresses";
import { editionOf } from "../../data/copies";
import { isLimited, type Library } from "../../data/library";
import { type Item, rarityOf } from "../../data/scan";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { Icon } from "../../ui/Icon";
import { RarityStamp } from "../../ui/Rarity";
import { Thumb } from "../../ui/Row";
import { doubtOf } from "./list";

/** Set code and rarity: the full name where there is room, its stamp on a phone. */
export function ItemPrinting({ item, library }: { item: Item; library: Library | undefined }) {
  const rarity = rarityOf(library, item.rarity);
  return (
    <span className="scan-printing">
      <span>{item.set_code ?? (item.state === "reading" ? "Reading the code" : "No set code yet")}</span>
      {rarity && <><span className="scan-stamp"><RarityStamp rarity={rarity} /></span><span className="scan-rarity">{rarity.label}</span></>}
    </span>
  );
}

/** Language, condition and edition as far as they are known. An edition that was not read stays open; it is not unlimited. */
export function ItemMarks({ item, library, place = false }: { item: Item; library: Library | undefined; place?: boolean }) {
  const vocabulary = library?.vocabulary;
  const language = item.language ? (vocabulary?.languages.find(({ id }) => id === item.language) ?? { id: item.language, label: item.language }) : undefined;
  const condition = vocabulary?.conditions.find(({ id }) => id === item.condition) ?? { id: item.condition, label: item.condition, short: item.condition };
  const traits = language && {
    language, condition, firstEdition: item.first_edition === true, limited: vocabulary !== undefined && item.set_code !== null && isLimited(vocabulary, item.set_code),
  };
  return (
    <>
      {traits && <CopyMarks traits={traits} />}
      {place && item.storage && traits && <StoragePlace traits={{ ...traits, storage: item.storage, position: item.position }} />}
    </>
  );
}

export const ItemThumb = ({ item }: { item: Item }) => <Thumb picture={item.image_id === null ? undefined : cardPicture(item.image_id)} />;

/** What is unsure about a card, instead of its price. On a phone one word below the sign, so that the row keeps its two lines. */
export function ItemDoubt({ item }: { item: Item }) {
  const doubt = doubtOf(item);
  if (!doubt) return null;
  return (
    <span className="scan-doubt">
      {item.state === "reading" ? <span className="spin" aria-hidden="true" /> : <Icon name="warning" />}
      <small className="scan-doubt-long">{doubt[0]}</small><small className="scan-doubt-word" aria-hidden="true">{doubt[1]}</small>
    </span>
  );
}

/** Everything about a card in words, for its bubble. */
export function itemWords(item: Item): string {
  const edition = item.first_edition === null ? "Edition not read" : (editionOf({ firstEdition: item.first_edition, limited: false })?.name ?? "Unlimited");
  return [[item.set_code, item.rarity].filter(Boolean).join(", "), [item.language, edition, item.condition].filter(Boolean).join(", "), [item.storage, item.position].filter(Boolean).join(", ")]
    .filter(Boolean).join("\n");
}

