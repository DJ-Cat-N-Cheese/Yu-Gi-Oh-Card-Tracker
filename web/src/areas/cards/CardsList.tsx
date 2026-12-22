import type { CSSProperties } from "react";

import { summarise } from "../../data/copies";
import { type Library, traitsOf } from "../../data/library";
import { type Result, rowPrice } from "../../data/query/evaluate";
import { CopyMarks, LanguageFlags, ScansMark, StoragePlace } from "../../ui/CopyMarks";
import { counted } from "../../ui/Figures";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { VirtualList } from "../../ui/Virtual";
import type { RowParts } from "./CollectionPage";

/** The same as the pictures, a line each. With "printings" every kind of copy has its own line, with its place. */
export function CardsList({ library, result, parts }: { library: Library; result: Result; parts: (row: number) => RowParts }) {
  return (
    <div className="cards-list">
      <VirtualList
        id={`collection-list-${result.view}`}
        label={result.view === "cards" ? "Cards" : "Copies"}
        count={result.totals.rows}
        rowHeight={64}
        render={(row) => {
          const { key, ...rest } = parts(row);
          return <Line key={key || row} library={library} result={result} row={row} {...rest} />;
        }}
      />
    </div>
  );
}

const hidden = { visibility: "hidden" } satisfies CSSProperties;

function Line({ library, result, row, name, to, picture, stacks, select, nearMint, showPrices }: Omit<RowParts, "key"> & { library: Library; result: Result; row: number }) {
  const { printings, rarities } = library;
  const printing = result.printing[row]!;
  const stack = result.stack[row]!;
  const copies = result.copies[row]!;
  const isCard = result.view === "cards";
  const traits = stack >= 0 ? traitsOf(library, stack) : undefined;
  const code = isCard || printing < 0 ? undefined : stack >= 0 ? library.stacks.code[stack]! : printings.code[printing]!;
  return (
    <Row
      title={name}
      {...(select ? { select: { name, ...select } } : { to })}
      before={<Thumb picture={picture.address} />}
      detail={
        <span className="cards-cells">
          {code && <span className="cards-code">{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span>}
          <span className="cards-marks">
            {traits ? <CopyMarks traits={traits} always={nearMint} scans={picture.scans} /> : (
              <>{isCard && <LanguageFlags languages={summarise(library, stacks).languages} />}{picture.scans && <ScansMark scans={picture.scans} />}</>
            )}
          </span>
          {traits?.storage && <span className="cards-place"><StoragePlace traits={traits} /></span>}
        </span>
      }
      figure={
        <span className="cards-end">
          <span style={copies > 0 ? undefined : hidden} className="cards-count"><span aria-hidden="true">{copies.toLocaleString("en-US")}×</span><span className="sr">{counted(copies, "copy")}</span></span>
          {showPrices && <Price price={rowPrice(library, result, row)} />}
        </span>
      }
    />
  );
}
