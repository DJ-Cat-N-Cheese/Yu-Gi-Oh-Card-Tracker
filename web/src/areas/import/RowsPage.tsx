import "./import.css";

import { useNavigate } from "react-router";

import { NotSavedNote } from "../../ui/NotSavedNote";
import { Page } from "../../ui/Page";
import { useSaveImport } from "./data";
import { Rows } from "./Rows";
import { SaveButton, SaveNotes } from "./SaveImport";
import { WithDraft } from "./useDraft";
import { copies, isOrder, number, some, targetName, titleOf } from "./words";

/** Every row of any kind of import, before it is saved and after. */
export function Component() {
  const navigate = useNavigate();
  return (
    <WithDraft title="All rows">
      {(draft, library) => <Content key={draft.id} draft={draft} library={library} onSaved={() => void navigate(`/import/${draft.id}`, { replace: true })} />}
    </WithDraft>
  );
}

function Content({ draft, library, onSaved }: Parameters<typeof Rows>[0] & { onSaved: () => void }) {
  const save = useSaveImport(draft.id, onSaved);
  const { preview, saves: { open_rows: open } } = draft;
  const saved = draft.state === "committed";
  return (
    <Page title="All rows" intro={`${titleOf(draft)}, to ${targetName(draft)}.${saved ? "" : " Nothing is saved yet."}`}>
      {saved && <NotSavedNote change={save} />}
      <Rows draft={draft} library={library} />
      {!saved && !isOrder(draft) && (
        <div className="import-foot">
          <SaveNotes draft={draft} save={save} />
          {!draft.block_reason && <div className="import-bar"><span><b>{copies(preview.after)}</b><small>{number(preview.before)} now{open > 0 && `, ${some(open, "row")} ${open === 1 ? "stays" : "stay"} here`}</small></span><SaveButton draft={draft} save={save} /></div>}
        </div>
      )}
    </Page>
  );
}
