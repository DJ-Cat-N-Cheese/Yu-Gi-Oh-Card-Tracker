import "./history.css";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Navigate } from "react-router";

import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useChoice } from "../../data/choice";
import { useOpenCollection } from "../../data/openCollection";
import { Button, ButtonLink } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { Switch } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { useAddress } from "../../ui/useAddress";
import { type EventFilter, eventsQuery, FILTERS, LOG_FILTERS, weeksQuery } from "./data";
import { EventWindow } from "./EventWindow";
import { Sum } from "./Sum";
import { byDay, dayWords, detailOf, type Entry, folded, hiddenWords, iconOf, partsOf, picturesOf, titleOf } from "./words";

const NAMES: Record<EventFilter, string> = {
  added: "Added", removed: "Removed", moved: "Moved", changed: "Changed", bought: "Bought", sold: "Sold", opened: "Opened", banlists: "Ban lists", decks: "Decks", updates: "Updates",
};
const PICTURES = 8;

/** Which cards came, went and moved, and when. The rest only with the switch. */
export function Component() {
  const [params, setParams] = useAddress();
  const { file, error: noCollection } = useOpenCollection();
  const kind = FILTERS.find((one) => one === params.get("show"));
  const [everything, setEverything] = useChoice("history.everything", false);
  const events = useInfiniteQuery(eventsQuery(noCollection ? null : file, kind, everything));
  const [open, setOpen] = useState<Entry>();
  const days = useMemo(() => byDay(folded(events.data?.pages.flatMap((page) => page.events) ?? [])), [events.data]);

  const hidden = kind || everything ? "" : hiddenWords(events.data?.pages.map((page) => page.hidden) ?? []);

  // An address of the old page: its filters are those of the full log.
  if ([...LOG_FILTERS, "q"].some((name) => params.has(name))) return <Navigate to={`/history/log?${params}`} replace />;

  const show = (next: EventFilter | undefined) => setParams(next ? { show: next } : {}, { replace: true, preventScrollReset: true });
  return (
    <Page title="History" actions={<ButtonLink to="/history/log"><Icon name="list" />Full log</ButtonLink>}>
      <Weeks file={noCollection ? null : file} />
      <div className="history-filters">
        <Chips label="Show">
          <Chip on={kind === undefined} onChange={() => show(undefined)}>All</Chip>
          {FILTERS.filter((one) => one !== "updates" || everything || kind === one).map((one) => <Chip key={one} on={kind === one} onChange={(on) => show(on ? one : undefined)}>{NAMES[one]}</Chip>)}
        </Chips>
        <Switch label="Show everything" checked={everything} onChange={({ target }) => setEverything(target.checked)} />
      </div>
      {hidden && days.length > 0 && <p className="small history-hidden">{hidden}</p>}
      {events.data
        ? days.length > 0
          ? (
            <div className={events.isPlaceholderData ? "history-days history-days--old" : "history-days"}>
              {days.map(({ day, entries }) => {
                const { name, date } = dayWords(entries[0]![0].at);
                return (
                  <section key={day} className="history-day" aria-label={`${name}, ${date}`}>
                    <h2>{name} <small>{date}</small></h2>
                    <ul>{entries.map((entry) => <EntryRow key={entry.at(-1)!.id} entry={entry} file={file} onOpen={() => setOpen(entry)} />)}</ul>
                  </section>
                );
              })}
            </div>
          )
          : kind
            ? <Empty icon="history" title={`Nothing under ${NAMES[kind]} yet`} action={<Button look="main" onClick={() => show(undefined)}>Show all</Button>} />
            : hidden
              ? <Empty icon="history" title="No card was added, removed or moved yet" action={<ButtonLink look="main" to="/scan">Add cards</ButtonLink>}>{hidden}</Empty>
              : <Empty icon="history" title="Nothing has happened yet" action={<ButtonLink look="main" to="/scan">Add cards</ButtonLink>}>Every card you add, move or sell stands here, and can be undone.</Empty>
        : events.error
          ? <Empty icon="warning" title="The history could not be loaded" action={<Button look="main" onClick={() => void events.refetch()}>Try again</Button>}>Nothing is lost. {messageOf(events.error)}</Empty>
          : <LoadingRows label="Loading the history" />}
      {events.data && events.error && <Note kind="warn" action={<Button small onClick={() => void events.refetch()}>Try again</Button>}>{messageOf(events.error)}</Note>}
      {events.hasNextPage && <div className="history-more"><Button busy={events.isFetchingNextPage} onClick={() => void events.fetchNextPage()}>Show older</Button></div>}
      <EventWindow entry={open} file={file} onClose={() => setOpen(undefined)} />
    </Page>
  );
}

const short = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const dayName = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

/** Copies added and removed in the last twelve weeks. */
function Weeks({ file }: { file: string | null | undefined }) {
  const { data, error } = useQuery(weeksQuery(file));
  if (error && !data) return null; // the list below says what is wrong
  if (!data) return <Bone className="history-weeks-bone" />;
  const added = data.reduce((sum, week) => sum + week.added, 0);
  const removed = data.reduce((sum, week) => sum + week.removed, 0);
  if (added + removed === 0) return null; // an empty chart says nothing
  const most = Math.max(1, ...data.map((week) => Math.max(week.added, week.removed)));
  return (
    <section className="history-weeks" aria-labelledby="history-weeks">
      <div>
        <h2 id="history-weeks">Last 12 weeks <small>+{counted(added, "card")}, −{counted(removed, "card")}</small></h2>
        <p aria-hidden="true"><span className="history-key">Added</span><span className="history-key history-key--less">Removed</span></p>
      </div>
      <ol>
        {data.map((week, at) => (
          <li key={week.start} className={at === data.length - 1 ? "history-now" : undefined}>
            <span className="sr">{at === data.length - 1 ? "This week" : `Week from ${dayName.format(new Date(week.start))}`}: {week.added} added, {week.removed} removed</span>
            <span aria-hidden="true">
              <em>{week.added > 0 && `+${short.format(week.added)}`}</em>
              <i style={{ height: `${(week.added / most) * 100}px` }} />
              <u style={{ height: `${(week.removed / most) * 30}px` }}>{week.removed > 0 && <em>−{short.format(week.removed)}</em>}</u>
              <small>{at === data.length - 1 ? "This week" : at % 4 === 0 && dayName.format(new Date(week.start))}</small>
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function EntryRow({ entry, file, onOpen }: { entry: Entry; file: string | null | undefined; onOpen: () => void }) {
  const parts = partsOf(entry, PICTURES);
  const decks = parts.length === 0 ? picturesOf(entry) : [];
  return (
    <li className={entry[0].undone ? "history-entry history-entry--undone" : "history-entry"}>
      <span className="history-icon"><Icon name={iconOf(entry)} /></span>
      <div>
        <h3><button type="button" aria-haspopup="dialog" onClick={onOpen}>{titleOf(entry)}</button></h3>
        <p className="small">{detailOf(entry, file)}</p>
        {parts.map(({ change, copies, pictures, more }) => (
          <div key={change} className={`history-part history-part--${change}`}>
            <Sum change={change} copies={copies} />
            {pictures.length > 0 && <Strip pictures={pictures} more={more} />}
          </div>
        ))}
        {decks.length > 0 && <Strip pictures={decks.slice(0, PICTURES)} more={0} />}
      </div>
    </li>
  );
}

function Strip({ pictures, more }: { pictures: { key: string; picture: number; name: string }[]; more: number }) {
  return (
    <div className="history-strip" aria-hidden="true">
      {pictures.map(({ key, picture, name }) => <Picture key={key} picture={picture} name={name} />)}
      {more > 0 && <span>+{more.toLocaleString("en-US")}</span>}
    </div>
  );
}

function Picture({ picture, name }: { picture: number; name: string }) {
  const [failed, setFailed] = useState(false);
  return failed ? <i>{name}</i> : <img src={cardPicture(picture)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />;
}
