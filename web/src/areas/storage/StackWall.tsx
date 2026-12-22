import { sharedCode, summarise } from "../../data/copies";
import type { Library } from "../../data/library";
import { type Result, rowPrice } from "../../data/query/evaluate";
import type { RowParts } from "../../ui/CardLines";
import { CardTile, type CardTileProps } from "../../ui/CardTile";
import { useDrag } from "../../ui/dnd/Places";
import { VirtualWall } from "../../ui/Virtual";

/** Every kind of copy as a picture of its own. `lifts`: it can be dragged to a section. */
export function StackWall({ id, library, result, parts, lifts }: { id: string; library: Library; result: Result; parts: (row: number) => RowParts; lifts: boolean }) {
  const { printings, rarities } = library;
  return (
    <VirtualWall
      id={id}
      label="Copies"
      count={result.totals.rows}
      render={(row) => {
        const printing = result.printing[row]!;
        const { key, name, to, picture, stacks, select, nearMint, showPrices } = parts(row);
        return (
          <DragTile
            key={key}
            item={lifts ? key : undefined}
            name={name}
            to={to}
            picture={picture.address}
            scans={picture.scans}
            select={select}
            count={result.copies[row]!}
            price={rowPrice(library, result, row)}
            showPrice={showPrices}
            copies={summarise(library, stacks, nearMint)}
            first={row < 14}
            code={sharedCode(library, stacks) ?? printings.code[printing]!}
            rarity={rarities[printings.rarity[printing]!]!}
          />
        );
      }}
    />
  );
}

function DragTile({ item, ...tile }: CardTileProps & { item: string | undefined }) {
  return <CardTile {...tile} drag={useDrag(item)} />;
}
