import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Chip, Chips, MenuChip } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Empty } from "../../ui/Page";
import { useAddress } from "../../ui/useAddress";
import { VirtualList } from "../../ui/Virtual";
import { useArrived } from "../../ui/useArrived";
import { ChangeShown } from "./ChangeShown";
import { countQuery, type Draft, type ImportRow, type Order, type RowFilter, rowsQuery } from "./data";
import { OrderRowDialog, RowRefund } from "./OrderChanges";
import { RowDialog } from "./RowDialog";
import { RowLine } from "./RowLine";
import { isLeftOut, isOpen, isOrder, number, PART_FILTER, PART_WORDS, partCounts, PARTS, some } from "./words";

const ORDERS: Record<Order, string> = { position: "As in the file", name: "By name", set: "By set", quantity: "By copies", price: "By price", status: "By result" };
const WAIT_MS = 200;

function useLater(value: string): string {
  const [later, setLater] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setLater(value), WAIT_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return later;
}

const setOf = (row: ImportRow): string => row.printing?.set_name || row.printing?.set_code.split("-", 1)[0] || "No set yet";

/** Every row of an import: found, corrected, left out. What is searched and filtered stands in the address. */
export function Rows({ draft, library }: { draft: Draft; library: Library | undefined }) {
  const [params, setParams] = useAddress();
  const [open, setOpen] = useState<number>();
  const [ordered, setOrdered] = useState<ImportRow>();
  const [refunding, setRefunding] = useState<ImportRow>();
  const [changing, setChanging] = useState(false);
  const text = params.get("q") ?? "";
  const q = useLater(text).trim();
  const part = PARTS.find((one) => one === params.get("part"));
  const set = params.get("set");
  const order = (Object.keys(ORDERS) as Order[]).find((one) => one === params.get("order")) ?? "position";
  const put = (name: string, value: string | null | undefined) => setParams((before) => {
    const next = new URLSearchParams(before);
    if (value) next.set(name, value);
    else next.delete(name);
    return next;
  }, { replace: true, preventScrollReset: true });

  const filter = useMemo<RowFilter>(() => ({ ...(q && { q }), ...(part && PART_FILTER[part]), ...(set && { set }) }), [part, q, set]);
  const { data, error, refetch, hasNextPage, isFetchingNextPage, fetchNextPage } = useInfiniteQuery(rowsQuery(draft.id, filter, order));
  const { data: noted = 0, isPending: isCounting } = useQuery(countQuery(draft.id, "noted"));
  const arrived = useArrived(isCounting);
  const rows = arrived ? data?.pages.flatMap((page) => page.rows) : undefined;
  const total = data?.pages.at(-1)?.total ?? 0;
  const counts = partCounts(draft, noted);
  const sets = Object.entries(data?.pages[0]?.facets.set ?? {}).toSorted(([a], [b]) => a.localeCompare(b));
  const ready = draft.state === "ready";
  const narrowed = q !== "" || part !== undefined || set !== null;
  return (
    <section className="import-rows" aria-label="Rows">
      <div className="import-tools">
        <SearchInput label="Card, code or line" value={text} onChange={(value) => put("q", value)} />
        <Chips label="Show">
          <Chip on={part === undefined} onChange={() => put("part", null)}>All {number(draft.rows)}</Chip>
          {PARTS.filter((one) => counts[one] > 0 || one === part).map((one) => <Chip key={one} on={one === part} onChange={(on) => put("part", on ? one : null)}>{PART_WORDS[one]} {number(counts[one])}</Chip>)}
        </Chips>
        <div className="import-tools-end">
          <MenuChip label="Order" on={order !== "position"} entries={(Object.keys(ORDERS) as Order[]).map((one) => ({ label: ORDERS[one], checked: one === order, onSelect: () => put("order", one === "position" ? null : one) }))}>{ORDERS[order]}</MenuChip>
          {(sets.length > 1 || set) && (
            <MenuChip label="Set" on={set !== null} entries={[{ label: "All sets", checked: set === null, onSelect: () => put("set", null) }, ...sets.map(([code, count]) => ({ label: `${code} (${number(count)})`, checked: code === set, onSelect: () => put("set", code) }))]}>{set ?? "All sets"}</MenuChip>
          )}
          {ready && total > 1 && <Button small onClick={() => setChanging(true)}>Change {narrowed ? `these ${number(total)}` : `all ${number(total)}`}</Button>}
        </div>
      </div>
      {error && !data && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The rows could not be loaded. {messageOf(error)}</Note>}
      {!rows && !error && <LoadingRows label="Loading the rows" />}
      {rows?.length === 0 && (
        <Empty icon={part === "decide" || part === "unread" ? "check" : "search"} title={(part === "decide" || part === "unread") && !q ? "Nothing left to decide" : "No row fits"} action={narrowed && <Button onClick={() => setParams({}, { replace: true })}>Show all rows</Button>} />
      )}
      {rows && rows.length > 0 && (
        <VirtualList
          id={`import/${draft.id}`} label="Rows" count={rows.length} rowHeight={76}
          render={(index) => {
            const row = rows[index]!;
            const heading = order === "set" && (index === 0 || setOf(rows[index - 1]!) !== setOf(row)) ? setOf(row) : undefined;
            return <RowLine key={row.id} row={row} draft={draft} library={library} heading={heading} onOpen={() => (isOrder(draft) && !isOpen(row) && !isLeftOut(row) ? setOrdered(row) : setOpen(row.id))} onRefund={() => setRefunding(row)} />;
          }}
        />
      )}
      {hasNextPage && rows && <div><Button busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>Show more, {some(total - rows.length, "row")} left</Button></div>}
      {ordered && <OrderRowDialog key={ordered.id} row={ordered} draft={draft} library={library} onClose={() => setOrdered(undefined)} onCorrect={() => { setOrdered(undefined); setOpen(ordered.id); }} />}
      {refunding && <RowRefund key={refunding.id} row={refunding} draft={draft} onClose={() => setRefunding(undefined)} />}
      <RowDialog row={open} pages={data?.pages} draft={draft} library={library} onClose={() => setOpen(undefined)} />
      <ChangeShown open={changing} draft={draft} library={library} filter={filter} count={total} onClose={() => setChanging(false)} />
    </section>
  );
}
