import { useQuery } from "@tanstack/react-query";

import { historyStatusQuery } from "../data/history";
import { ButtonLink } from "../ui/Button";
import { Note } from "../ui/Note";

/** On every page while changes are waiting to be written to the history. */
export function HistoryWarning() {
  const { data: status } = useQuery(historyStatusQuery);
  if (!status || status.healthy) return null;
  const waiting = status.pending === 1 ? "1 history entry is" : `${status.pending} history entries are`;
  return (
    <div className="shell-note" role="alert">
      <Note kind="warn" action={<ButtonLink to="/history" small>Open History</ButtonLink>}>
        {waiting} waiting to be written. Your changes themselves are saved.
      </Note>
    </div>
  );
}
