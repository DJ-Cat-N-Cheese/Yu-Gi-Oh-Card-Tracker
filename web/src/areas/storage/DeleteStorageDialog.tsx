import { useState } from "react";

import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { RadioList, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { NotSavedNote } from "../../ui/NotSavedNote";
import type { useDeleteStorage } from "./useDeleteStorage";

interface DeleteProps {
  open: boolean;
  onClose: () => void;
  name: string;
  copies: number;
  others: readonly string[];
  change: ReturnType<typeof useDeleteStorage>;
}

/** Only asked where there is a choice: the storage has cards. */
export function DeleteStorageDialog({ open, onClose, name, copies, others, change }: DeleteProps) {
  const [where, setWhere] = useState<"none" | "other">("none");
  const [other, setOther] = useState("");
  const target = others.includes(other) ? other : (others[0] ?? "");
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Delete ${name}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="danger" busy={change.busy} onClick={() => change.run({ name, to: where === "other" ? target : null })}>Delete storage</Button></>}
    >
      <p>No card is lost. {copies === 1 ? "1 copy is" : `${counted(copies, "copy")} are`} in it.</p>
      <RadioList label="Its cards" value={where} onChange={setWhere} options={[{ value: "none", label: "Leave them without a storage" }, ...(others.length > 0 ? [{ value: "other" as const, label: "Move them to another storage" }] : [])]} />
      {where === "other" && <Select label="Storage" value={target} onChange={(event) => setOther(event.target.value)}>{others.map((one) => <option key={one}>{one}</option>)}</Select>}
      <NotSavedNote change={change} />
    </Dialog>
  );
}
