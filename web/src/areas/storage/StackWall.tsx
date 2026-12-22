import { sharedCode, summarise } from "../../data/copies";
import type { Library } from "../../data/library";
import { readSection, readSlot, slotName } from "../../data/positions";
import { type Result, rowPrice } from "../../data/query/evaluate";
import type { RowParts } from "../../ui/CardLines";
import { CardTile, type CardTileProps } from "../../ui/CardTile";
import { useDrag } from "../../ui/dnd/Places";
import { VirtualWall } from "../../ui/Virtual";

/** Every kind of copy as a picture of its own. `lifts`: it can be dragged to a section. `at`: the place that a link named. */
export function StackWall({ id, library, result, parts, lifts, at }: { id: string; library: Library; result: Result; parts: (row: number) => RowParts; lifts: boolean; at: string | null }) {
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
            stack={key}
            lifts={lifts}
            isHere={isAt(at, library.stacks.position[result.stack[row]!]!)}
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

/** Whether the link named this place. A section is marked by its tab. */
function isAt(at: string | null, position: string | null): boolean {
  if (!at || !position || readSection(at) !== undefined) return false;
  const [named, own] = [readSlot(at), readSlot(position)];
  return named && own ? slotName(named) === slotName(own) : position === at;
}

function DragTile({ stack, lifts, isHere, ...tile }: CardTileProps & { stack: string; lifts: boolean; isHere: boolean }) {
  const marks = { "data-stack": stack, "data-here": isHere || undefined };
  return <CardTile {...tile} drag={{ ...useDrag(lifts ? stack : undefined), ...marks } as CardTileProps["drag"]} />;
}
