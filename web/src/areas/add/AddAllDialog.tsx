import type { FormEvent } from "react";

import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { fieldsReady } from "../../ui/useField";
import { useGuard } from "./Guard";

interface Props {
  count: number;
  onAdd: () => void;
  onClose: () => void;
}

const FORM = "add-all";

/** Only without a search and filters: then it is every card there is, and hardly ever meant. */
export function AddAllDialog({ open, ...rest }: Props & { open: boolean }) {
  return (
    <Dialog open={open} onClose={rest.onClose} title="Add every printing there is" actions={<><Button onClick={rest.onClose}>Cancel</Button><Button look="main" type="submit" form={FORM}>Add all</Button></>}>
      <AllForm {...rest} />
    </Dialog>
  );
}

function AllForm({ count, onAdd, onClose }: Props) {
  const { field, note } = useGuard(true, count);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [field])) return;
    onAdd();
    onClose();
  };
  return <form id={FORM} onSubmit={submit}>{note(`add one copy of each of ${count.toLocaleString("en-US")} printings`)}</form>;
}
