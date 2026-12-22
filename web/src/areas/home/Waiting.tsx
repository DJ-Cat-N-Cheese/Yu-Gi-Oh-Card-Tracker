import type { UseQueryResult } from "@tanstack/react-query";

import { messageOf } from "../../api/errors";
import { Button } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import type { IconName } from "../../ui/icons";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";
import type { Status } from "./data";

interface Line {
  key: string;
  icon: IconName;
  title: string;
  detail?: string | undefined;
  to: string;
}
const NAMES: Record<Status["failed"][number], string> = { scans_to_check: "the scans to check", openings: "the openings", imports: "the imports", failed_updates: "the updates", own_changes: "your changes to cards", money: "the purchases" };
const several = (number: number, one: string, more: string) => `${number.toLocaleString("en-US")} ${number === 1 ? one : more}`;

export function linesOf({ openings, scans_to_check: scans, imports, failed_updates: updates, own_changes: own }: Status): Line[] {
  return [
    // First: no card can be changed until it is decided.
    ...(own?.missing ? [{ key: "own", icon: "warning", title: `${own.missing.toLocaleString("en-US")} of your changes to cards ${own.missing === 1 ? "is" : "are"} missing`, detail: "Bring back or leave out", to: "/updates" } as const] : []),
    ...(own?.damaged ? [{ key: "own", icon: "warning", title: "The file with your changes to cards is damaged", to: "/updates" } as const] : []),
    ...(openings ?? []).map(({ id, name, pack, packs_closed: closed }): Line => ({
      key: id,
      icon: "sealed",
      title: pack ? `Continue pack ${pack}` : `Continue ${name || "opening"}`,
      detail: [pack ? name : "", closed ? `${several(closed, "pack", "packs")} still closed` : ""].filter(Boolean).join(", ") || undefined,
      to: "/sealed",
    })),
    ...(scans ? [{ key: "scans", icon: "camera", title: `${several(scans, "scan", "scans")} to check`, to: "/review" } as const] : []),
    ...(imports ?? []).map(({ id, filename, rows }): Line => ({ key: id, icon: "file", title: "Finish an import", detail: [filename, several(rows, "row", "rows")].filter(Boolean).join(", "), to: "/import" })),
    ...(updates?.length ? [{ key: "updates", icon: "refresh", title: `${several(updates.length, "update", "updates")} failed`, detail: updates.join(", "), to: "/updates" } as const] : []),
  ];
}

/** What only goes on when somebody decides something. */
export function Waiting({ status: { data, error, refetch } }: { status: UseQueryResult<Status> }) {
  const lines = data ? linesOf(data) : [];
  const failed = data?.failed.filter((part) => part !== "money") ?? [];
  const again = <Button small onClick={() => void refetch()}>Try again</Button>;
  return (
    <section className="home-waiting" aria-labelledby="home-waiting">
      <h2 id="home-waiting">Waiting for you</h2>
      {!data ? (error ? <Note kind="bad" action={again}>This could not be loaded. {messageOf(error)}</Note> : <LoadingRows count={3} label="Loading what waits" />) : (
        <>
          {lines.length > 0 && (
            <List label="Waiting for you">
              {lines.map(({ key, icon, ...line }) => <Row key={key} before={<Icon name={icon} />} actions={<Icon name="forward" />} {...line} />)}
            </List>
          )}
          {failed.length > 0 && <Note kind="warn" action={again}>Not known at the moment: {failed.map((part) => NAMES[part]).join(", ")}.</Note>}
          {lines.length === 0 && failed.length === 0 && <p className="small">Nothing. Everything is done.</p>}
        </>
      )}
    </section>
  );
}
