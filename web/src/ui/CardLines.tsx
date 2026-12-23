import "./CardLines.css";

import type { CSSProperties } from "react";

import { summarise } from "../data/copies";
import { type Library, traitsOf } from "../data/library";
import { type Result, rowPrice } from "../data/query/evaluate";
import type { RowPicture } from "../data/rowPicture";
import { CopyMarks, LanguageFlags, ScansMark, StoragePlace } from "./CopyMarks";
import { counted } from "./Figures";
import { PlacesOf } from "./PlacesOf";
import { Price } from "./Price";
import { RarityStamp } from "./Rarity";
import { Row, Thumb } from "./Row";
import { VirtualList } from "./Virtual";

/** What one row shows, as a picture or as a line. */
export interface RowParts {
  key: string;
  name: string;
  to: string;
  picture: RowPicture;
  /** The copies behind it. */
  stacks: readonly number[];
  select: { checked: boolean; some?: boolean; onChange: (checked: boolean) => void } | undefined;
  nearMint: boolean;
  showPrices: boolean;
  /** Type, race and level, if that was chosen. */
  facts?: string | undefined;
  /** The place of the copies leads to their storage. */
  leads?: boolean;
  /** A link led to this one. */
  isHere?: boolean;
}

/** The same as the pictures, a line each. With "printings" every kind of copy has its own line, with its place. */
export function CardLines({ id = "collection", library, result, parts, keyAt, goTo }: { id?: string; goTo?: number | undefined; library: Library; result: Result; parts: (row: number) => RowParts; keyAt?: (row: number) => string }) {
  return (
    <div className="lines-list">
      <VirtualList
        id={`${id}-list-${result.view}`}
        label={result.view === "cards" ? "Cards" : "Copies"}
        count={result.totals.rows}
        rowHeight={64}
        goTo={goTo}
        keyAt={keyAt}
        render={(row) => {
          const { key, ...rest } = parts(row);
          return <Line key={key || row} stackKey={key} library={library} result={result} row={row} {...rest} />;
        }}
      />
    </div>
  );
}

const hidden = { visibility: "hidden" } satisfies CSSProperties;

function Line({ stackKey, library, result, row, name, to, picture, stacks, select, nearMint, showPrices, facts, leads = false, isHere = false }: Omit<RowParts, "key"> & { stackKey: string; library: Library; result: Result; row: number }) {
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
      state={isHere ? "here" : undefined}
      {...(select ? { select: { name, ...select }, card: to } : { to })}
      before={<Thumb picture={picture.address} />}
      detail={
        <span className="lines-cells" data-stack={stackKey || undefined}>
          {code && <span className="lines-code">{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span>}
          {facts !== undefined && <span className="lines-facts">{facts}</span>}
          <span className="lines-marks">
            {traits ? <CopyMarks traits={traits} always={nearMint} scans={picture.scans} /> : (
              <>{isCard && <LanguageFlags languages={summarise(library, stacks).languages} />}{picture.scans && <ScansMark scans={picture.scans} />}</>
            )}
          </span>
          {leads && !select ? <span className="lines-place"><PlacesOf library={library} stacks={stacks} name={name} /></span>
            : traits?.storage && <span className="lines-place"><StoragePlace traits={traits} /></span>}
        </span>
      }
      figure={
        <span className="lines-end">
          <span style={copies > 0 ? undefined : hidden} className="lines-count"><span aria-hidden="true">{copies.toLocaleString("en-US")}×</span><span className="sr">{counted(copies, "copy")}</span></span>
          {showPrices && <Price price={rowPrice(library, result, row)} />}
        </span>
      }
    />
  );
}
