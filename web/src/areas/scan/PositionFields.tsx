import { useState } from "react";

import { TextField } from "../../ui/Field";
import { askedFor, pageProblem, positionOf, slotProblem, type Typed, typedOf } from "./position";

/** Where in its storage a card is. `isThere`: the storage is the one the position belongs to; another one starts without. */
export function usePosition(position: string | null, isThere: boolean, type: string | undefined) {
  const start = isThere ? position : null;
  const [typed, setTyped] = useState<{ start: string | null; type: string | undefined; is: Typed }>();
  const [left, setLeft] = useState<ReadonlySet<keyof Typed>>(new Set());
  const is = typed?.start === start && typed.type === type ? typed.is : typedOf(start);
  const asked = askedFor(start, type);
  const fieldOf = (name: keyof Typed, wrong?: string) => {
    const problem = asked === "slot" ? wrong : undefined;
    const show = () => setLeft((before) => new Set([...before, name]));
    return {
      problem, show,
      props: {
        value: is[name],
        error: left.has(name) ? problem : undefined,
        onChange: ({ target }: { target: { value: string } }) => setTyped({ start, type, is: { ...is, [name]: target.value } }),
        onBlur: () => {
          if (is[name].trim() !== "") show();
        },
      },
    };
  };
  const page = fieldOf("page", pageProblem(is));
  const slot = fieldOf("slot", slotProblem(is));
  return { asked, value: positionOf(is, start, asked), page, slot, section: fieldOf("section"), fields: [page, slot] };
}

/** Says what the numbers mean. Nothing where a storage has no places. */
export function PositionFields({ position: { asked, page, slot, section } }: { position: ReturnType<typeof usePosition> }) {
  if (asked === undefined) return null;
  if (asked === "section") return <TextField label="Section, optional" autoComplete="off" {...section.props} />;
  return (
    <fieldset className="scan-position">
      <legend>Place in the binder, optional</legend>
      <div className="scan-pair">
        <TextField label="Page" inputMode="numeric" autoComplete="off" {...page.props} />
        <TextField label="Slot" inputMode="numeric" autoComplete="off" {...slot.props} />
      </div>
    </fieldset>
  );
}
