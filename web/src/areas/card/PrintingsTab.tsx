import { useMemo, useState } from "react";

import { cardPicture } from "../../data/addresses";
import { copiesOf, groupOf, idOfPrinting, type Library, printingPrice } from "../../data/library";
import { longDate } from "../../data/money";
import { fold } from "../../data/text";
import { Button, IconButton } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { SearchInput, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { VirtualList } from "../../ui/Virtual";
import { artworkWords, NOT_LISTED } from "./queries";

const SEARCH_FROM = 8;

export interface PrintingsProps {
  library: Library;
  card: number;
  onOpen: (printing: number) => void;
  /** Undefined without a collection. */
  onAdd: ((printing: number) => void) | undefined;
}

/** Every printing that exists, each artwork on a line of its own. */
export function PrintingsTab({ library, card, onOpen, onAdd }: PrintingsProps) {
  const { printings, sets, rarities, cards } = library;
  const [text, setText] = useState("");
  const [onlyOwned, setOnlyOwned] = useState(false);
  const [rarity, setRarity] = useState("");
  const [image, setImage] = useState("");
  const all = useMemo(() => [...groupOf(library.printingsOfCard, card)], [library, card]);
  const images = cards.images[card]!;
  const imageOf = (printing: number) => printings.image[printing] ?? images[0];
  const found = useMemo(() => {
    const words = fold(text).split(" ").filter(Boolean);
    return all.filter((printing) => {
      const place = fold(`${printings.code[printing]} ${sets[printings.set[printing]!]!.name} ${rarities[printings.rarity[printing]!]!.label} ${rarities[printings.rarity[printing]!]!.short}`);
      return (
        words.every((word) => place.includes(word)) &&
        (!onlyOwned || copiesOf(library, printing) > 0) &&
        (rarity === "" || rarities[printings.rarity[printing]!]!.label === rarity) &&
        (image === "" || (printings.image[printing] ?? images[0]) === Number(image))
      );
    });
  }, [all, text, onlyOwned, rarity, image, library, printings, sets, rarities, images]);

  if (all.length === 0) return <p>The catalog lists no printing of this card. Add a copy with the set code on your card.</p>;
  const owned = all.filter((printing) => copiesOf(library, printing) > 0).length;
  const itsRarities = [...new Set(all.map((printing) => printings.rarity[printing]!))];
  const itsImages = images.filter((one) => all.some((printing) => imageOf(printing) === one));
  return (
    <div className="card-part">
      {all.length >= SEARCH_FROM && (
        <div className="card-filter">
          <SearchInput label="Set, code or rarity" value={text} onChange={setText} />
          <Chips label="Which printings">
            <Chip on={!onlyOwned} onChange={() => setOnlyOwned(false)}>{`All ${all.length}`}</Chip>
            <Chip on={onlyOwned} onChange={() => setOnlyOwned(true)}>{`Owned ${owned}`}</Chip>
          </Chips>
          {itsRarities.length > 1 && (
            <Select label="Rarity" value={rarity} onChange={(event) => setRarity(event.target.value)}>
              <option value="">Any</option>
              {itsRarities.map((one) => <option key={one} value={rarities[one]!.label}>{rarities[one]!.label}</option>)}
            </Select>
          )}
          {itsImages.length > 1 && (
            <Select label="Artwork" value={image} onChange={(event) => setImage(event.target.value)}>
              <option value="">Any</option>
              {itsImages.map((one) => <option key={one} value={one}>{`Artwork ${images.indexOf(one) + 1}`}</option>)}
            </Select>
          )}
        </div>
      )}
      <span className="sr" aria-live="polite">{counted(found.length, "printing")}</span>
      {found.length === 0 && (
        <p>No printing matches. <Button small onClick={() => { setText(""); setOnlyOwned(false); setRarity(""); setImage(""); }}>Show all {all.length}</Button></p>
      )}
      <VirtualList
        id={`printings-${cards.id[card]}`}
        label="Printings"
        count={found.length}
        rowHeight={78}
        render={(index) => {
          const printing = found[index]!;
          const set = sets[printings.set[printing]!]!;
          const { label } = rarities[printings.rarity[printing]!]!;
          const copies = copiesOf(library, printing);
          const picture = imageOf(printing);
          const code = printings.code[printing]!;
          return (
            <Row
              key={`${index} ${idOfPrinting(library, printing)}`}
              title={<>{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></>}
              detail={
                <span className="card-lines">
                  <span>{[label, printing < printings.listed ? set.name : NOT_LISTED, artworkWords(library, printing)].filter(Boolean).join(" · ")}</span>
                  <span>{[set.released && longDate(set.released), copies > 0 && `${copies.toLocaleString("en-US")} owned`].filter(Boolean).join(", ")}</span>
                </span>
              }
              before={<Thumb picture={picture === undefined ? undefined : cardPicture(picture)} />}
              onOpen={() => onOpen(printing)}
              figure={<Price price={printingPrice(library, printing)} />}
              actions={onAdd && <IconButton icon="plus" label={`Add a copy of ${code}, ${label}`} onClick={() => onAdd(printing)} />}
            />
          );
        }}
      />
    </div>
  );
}
