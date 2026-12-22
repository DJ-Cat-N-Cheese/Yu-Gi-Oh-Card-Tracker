import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { shortDate } from "../../data/money";
import { sizeWords } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";

const NAMES = { cardmarket: "Cardmarket", tcgplayer: "TCGplayer" };
const AGES = [90, 180, 365, 730];
const ageWords = (days: number): string => (days === 0 ? "Never" : days >= 365 ? `After ${days / 365} year${days >= 730 ? "s" : ""}` : `After ${days} days`);

const pricesQuery = (days: number) => ({
  queryKey: ["updates", "prices", days] as const,
  queryFn: ({ signal }: { signal: AbortSignal }) => take(api.GET("/api/v1/updates/prices", { params: { query: days > 0 ? { thin_after_days: days } : {} }, signal })),
});

/** The days whose prices are here, the space they take, and when old files go. */
export function PriceSpace() {
  const [asked, setAsked] = useState<number>();
  const { data } = useQuery(pricesQuery(0));
  const preview = useQuery({ ...pricesQuery(asked ?? 0), enabled: asked !== undefined && asked > 0 });
  const change = useChange({
    send: (days: number, once) => take(api.PATCH("/api/v1/updates", { body: { thin_prices_after_days: days }, headers: once })),
    refreshes: ["updates"],
    onSaved: () => {
      setAsked(undefined);
      say("Saved", { brief: true });
    },
  });
  if (!data) return <Loading />;
  const chosen = data.thin_prices_after_days;
  const thinning = preview.data?.thinning;
  return (
    <div className="updates-by-hand">
      <List label="Collected prices">
        {data.collected.map(({ source, days, first_day, last_day, missing_days, bytes, chart_bytes }) => (
          <Row
            key={source}
            title={NAMES[source]}
            detail={first_day && last_day ? `${shortDate(first_day)} to ${shortDate(last_day)}${missing_days.length > 0 ? `, ${missing_days.length} missing` : ""}` : "None yet"}
            tip={missing_days.length > 0 ? `Missing: ${missing_days.slice(0, 10).map(shortDate).join(", ")}${missing_days.length > 10 ? " and more" : ""}` : undefined}
            figure={days === 0 ? undefined : `${days.toLocaleString("en-US")} ${days === 1 ? "day" : "days"}, ${sizeWords(bytes + chart_bytes)}`}
          />
        ))}
      </List>
      <NotSavedNote change={change} />
      <Select label="Remove old daily files" value={chosen} onChange={({ target }) => (target.value === "0" ? change.run(0) : setAsked(Number(target.value)))}>
        {[...new Set([0, ...AGES, chosen])].toSorted((a, b) => a - b).map((days) => <option key={days} value={days}>{ageWords(days)}</option>)}
      </Select>
      <Dialog
        open={asked !== undefined}
        onClose={() => setAsked(undefined)}
        title="Remove old daily files?"
        actions={
          <>
            <Button onClick={() => setAsked(undefined)}>Keep them</Button>
            <Button look="danger" busy={change.busy} disabled={!thinning} onClick={() => asked !== undefined && change.run(asked)}>Remove</Button>
          </>
        }
      >
        {thinning ? (
          <>
            <p>{thinning.files.toLocaleString("en-US")} files go now, {sizeWords(thinning.frees_bytes)}.</p>
            <Note kind="warn">{thinning.lost_for_good}</Note>
          </>
        ) : <Loading />}
      </Dialog>
    </div>
  );
}
