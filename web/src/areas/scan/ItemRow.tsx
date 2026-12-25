import { cardPicture } from "../../data/addresses";
import { editionOf } from "../../data/copies";
import { isLimited, type Library } from "../../data/library";
import { type Item, rarityOf } from "../../data/scan";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { Icon } from "../../ui/Icon";
import { RarityStamp } from "../../ui/Rarity";
import { Thumb } from "../../ui/Row";
import { doubtOf, packName } from "./list";

/** Set code and rarity: the full name where there is room, its stamp on a phone. */
export function ItemPrinting({ item, library }: { item: Item; library: Library | undefined }) {
  const rarity = rarityOf(library, item.rarity);
  return (
    <span className="scan-printing">
      <span>{item.set_code ?? (item.state === "reading" ? "Being read" : "No set code yet")}</span>
      {rarity && <>{" "}<span className="scan-stamp"><RarityStamp rarity={rarity} room="wraps" /></span><span className="scan-rarity">{rarity.label}</span></>}
    </span>
  );
}

/** `P2-S8` as people say it. Anything else stays as it was typed. */
export const slotWords = (position: string): string => position.replace(/^P(\d+)-S(\d+)$/, "page $1, slot $2");
/** Where a card goes: storage, page and slot. */
export function Place({ storage, position }: { storage: string | null; position?: string | null }) {
  const where = position ? slotWords(position) : null;
  if (!storage && !where) return null;
  return <StoragePlace traits={{ storage: storage || null, position: where }} />;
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
      {place && <Place storage={item.storage} position={item.position} />}
    </>
  );
}

/** From which opened product and pack it came; a press changes that. `inPack`: the heading above says the product. */
export function ItemProduct({ item: { name, product, state }, inPack = false, onChange }: { item: Item; inPack?: boolean; onChange?: () => void }) {
  if (!product) return state === "saved" ? <span className="scan-from"><Icon name="check" />Saved</span> : null;
  const words = product.pack === 0 ? "in every copy" : `pack ${product.pack}`;
  if (!onChange) return <span className="scan-from"><Icon name="sealed" />{product.name}, {words}</span>;
  return (
    <button type="button" className="scan-from" aria-haspopup="dialog" aria-label={`${product.name}, ${words}: change where ${name ?? "this card"} is from`} data-tip="Change the product" onClick={onChange}>
      <Icon name="sealed" />{inPack ? packName(product) : `${product.name}, ${words}`}
    </button>
  );
}

/** The camera saw this card once more, and nobody knows whether one more copy was laid down. Nothing has to be done; one press counts it. */
export function SeenAgain({ item: { name, seen_again: again, state }, onOneMore }: { item: Item; onOneMore: () => void }) {
  if (again === null || state === "reading") return null;
  return (
    <button type="button" className="scan-from" aria-label={`Seen again: one more ${name ?? "card"}`} data-tip="Press if you laid down one more copy" onClick={onOneMore}>
      <Icon name="copies" />Seen again: one more?
    </button>
  );
}

/** The catalog's picture; as long as nobody knows the card, what the camera saw. */
export const pictureOfItem = ({ image_id: image, frame_url: frame }: Pick<Item, "image_id" | "frame_url">): string | undefined => (image !== null ? cardPicture(image) : frame ? `${frame}?view=row` : undefined);
export const ItemThumb = ({ item }: { item: Item }) => <Thumb picture={pictureOfItem(item)} />;

/** What is unsure about a card, instead of its price: one word below the sign, so that the row keeps its lines. The whole of it for a screen reader. */
export function ItemDoubt({ item }: { item: Pick<Item, "state" | "question"> }) {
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
  const edition = item.first_edition === null || item.open.includes("edition") ? "Edition unsure" : (editionOf({ firstEdition: item.first_edition, limited: false })?.name ?? "Unlimited");
  return [[item.set_code, item.rarity].filter(Boolean).join(", "), [item.language, edition, item.condition].filter(Boolean).join(", "), [item.storage, item.position && slotWords(item.position)].filter(Boolean).join(", ")]
    .filter(Boolean).join("\n");
}

