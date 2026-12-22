import { useId, useState } from "react";

import { useFormCollection } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { RadioList, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { NotSavedNote } from "../../ui/NotSavedNote";
import type { useDeleteStorage } from "./useDeleteStorage";

interface DeleteProps {
  open: boolean;
  onClose: () => void;
  file: string;
  name: string;
  copies: number;
  others: readonly string[];
  change: ReturnType<typeof useDeleteStorage>;
}

/** Only asked where there is a choice: the storage has cards. */
export function DeleteStorageDialog({ open, onClose, ...rest }: DeleteProps) {
  const form = useId();
  const { name, change } = rest;
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Delete ${name}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="danger" type="submit" form={form} busy={change.busy}>Delete storage</Button></>}
    >
      <Cards {...rest} id={form} />
    </Dialog>
  );
}

function Cards({ id, file: opened, name, copies, others, change }: Omit<DeleteProps, "open" | "onClose"> & { id: string }) {
  const file = useFormCollection(opened).file!;
  const [where, setWhere] = useState<"none" | "other">("none");
  const [other, setOther] = useState("");
  const target = others.includes(other) ? other : (others[0] ?? "");
  return (
    <form
      id={id}
      onSubmit={(event) => {
        event.preventDefault();
        change.run({ file, name, to: where === "other" ? target : null });
      }}
    >
      <p>No card is lost. {copies === 1 ? "1 copy is" : `${counted(copies, "copy")} are`} in it.</p>
      <RadioList label="Its cards" value={where} onChange={setWhere} options={[{ value: "none", label: "Leave them without a storage" }, ...(others.length > 0 ? [{ value: "other" as const, label: "Move them to another storage" }] : [])]} />
      {where === "other" && <Select label="Storage" value={target} onChange={(event) => setOther(event.target.value)}>{others.map((one) => <option key={one}>{one}</option>)}</Select>}
      <NotSavedNote change={change} />
    </form>
  );
}
