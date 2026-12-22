import { type FormEvent, useState } from "react";

import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { DateField } from "../../ui/Field";
import { type Range, RangeField } from "../../ui/RangeField";
import { fieldsReady } from "../../ui/useField";
import { useDay } from "../../ui/useReadField";
import type { SetFilter } from "./list";

const FORM = "sets-limits";
export type Limits = Pick<SetFilter, "from" | "to" | "least" | "most">;
export const NO_LIMITS: Limits = { from: null, to: null, least: null, most: null };

interface Props {
  limits: Limits;
  /** The most cards any set has. */
  largest: number;
  onChoose: (limits: Limits) => void;
  onClose: () => void;
}

/** From which day to which, and how many cards. */
export function LimitsDialog({ open, ...rest }: Props & { open: boolean }) {
  return (
    <Dialog
      open={open}
      onClose={rest.onClose}
      title="Filters"
      actions={
        <>
          <Button onClick={() => { rest.onChoose(NO_LIMITS); rest.onClose(); }}>Clear</Button>
          <Button look="main" type="submit" form={FORM}>Show sets</Button>
        </>
      }
    >
      <LimitsForm {...rest} />
    </Dialog>
  );
}

function LimitsForm({ limits, largest, onChoose, onClose }: Props) {
  const from = useDay({ optional: true, start: limits.from ?? undefined });
  const to = useDay({ optional: true, start: limits.to ?? undefined, check: (day) => (from.value !== null && day < from.value ? "This is before the first day" : undefined) });
  const [cards, setCards] = useState<Range>({ from: limits.least, to: limits.most });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [from, to])) return;
    onChoose({ from: from.value, to: to.value, least: cards.from, most: cards.to });
    onClose();
  };
  return (
    <form id={FORM} className="sets-form" onSubmit={submit}>
      <div className="sets-days">
        <DateField label="Released from" {...from.props} />
        <DateField label="Released until" {...to.props} />
      </div>
      <RangeField label="Number of cards" min={0} max={Math.max(1, largest)} value={cards} onChange={setCards} />
    </form>
  );
}
