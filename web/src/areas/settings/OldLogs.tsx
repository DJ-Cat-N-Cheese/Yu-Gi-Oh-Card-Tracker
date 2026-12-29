import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";

const lines = (count: number): string => `${count.toLocaleString("en-US")} ${count === 1 ? "line" : "lines"}`;

/** Doing it again adds nothing twice, so there is nothing to ask. */
export function OldLogs() {
  const [result, setResult] = useState<string>();
  const add = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/history/legacy-import", { headers: once })),
    refreshes: [],
    onSaved: (saved) => {
      if (!saved) return setResult("The old change logs are in the history.");
      const { lines: all, converted, already_present, superseded, invalid } = saved.totals;
      setResult(all === 0 ? "There are no old change logs." : [
        `${lines(converted)} added`,
        already_present + superseded > 0 && `${lines(already_present + superseded)} ${already_present + superseded === 1 ? "was" : "were"} there already`,
        invalid > 0 && `${lines(invalid)} cannot be read`,
      ].filter(Boolean).join(", "));
    },
  });
  return (
    <section aria-labelledby="settings-logs">
      <h3 id="settings-logs">Old change logs</h3>
      <p className="small">From versions before the history. The files stay.</p>
      <Button busy={add.busy} onClick={() => add.run(null)}>Add to the history</Button>
      <NotSavedNote change={add} />
      <div role="status">{result && <Note kind="good">{result}</Note>}</div>
    </section>
  );
}
