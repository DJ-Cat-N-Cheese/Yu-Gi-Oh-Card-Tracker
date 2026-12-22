import "./scan.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import type { Library } from "../../data/library";
import { cardsOf, type Item, itemsQuery, type ScanSession, sessionQuery, takeBack, useEditionForAll } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Figures } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { useKeys } from "../../ui/useKeys";
import { CameraView } from "./CameraView";
import { priceOf, seen, useClear, useSave, useItemsChange, useOneMore, useSameAgain, useSettings } from "./data";
import { exportSession } from "./export";
import { PAUSE } from "./icons";
import { ChangeDialog } from "./ItemDialog";
import { ItemMarks, ItemPrinting, ItemThumb, itemWords } from "./ItemRow";
import { isSameAgain } from "./line";
import { ago, doubtOf, valueOf } from "./list";
import { NewCards } from "./NewCards";
import { Pictures } from "./Pictures";
import { SaveCards } from "./SaveCards";
import { Diagnostics, ScanSettings } from "./ScanSettings";
import { useNow } from "./useNow";
import { type Scanner, useScanner } from "./useScanner";
import { type Target, useTarget } from "./useTarget";

const RECENT = 6;

/** Camera, what it found, and saving it. Everything else is one step away. */
export function Component() {
  const session = useQuery(sessionQuery);
  const items = useQuery(itemsQuery);
  const failed = session.data && items.data ? undefined : (session.error ?? items.error);
  if (failed) {
    return (
      <Page title="Scan">
        <Empty icon="warning" title="The scan session could not be loaded" action={<Button look="main" onClick={() => void Promise.all([session.refetch(), items.refetch()])}>Try again</Button>}>
          Nothing is lost. {messageOf(failed)}
        </Empty>
      </Page>
    );
  }
  if (!session.data || !items.data) {
    return (
      <Page title="Scan" bare>
        <div className="scan-page">
          <Bone className="scan-view scan-view--bone" />
          <LoadingRows label="Loading the session" count={RECENT} />
        </div>
      </Page>
    );
  }
  return <Scan session={session.data} items={items.data} />;
}

function Scan({ session, items }: { session: ScanSession; items: Item[] }) {
  const client = useQueryClient();
  const target = useTarget();
  const changeSettings = useSettings();
  const video = useRef<HTMLVideoElement>(null);
  const copy = useOneMore();
  const again = useSameAgain();
  const edition = useEditionForAll();
  const oneMore = (item: Item) => (isSameAgain(item) ? again : copy).run(item);
  const scanner = useScanner(video, oneMore);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { settings, counts } = session;

  const newest = items.at(-1);
  const latest = newest?.state === "reading" ? undefined : newest;
  const step = session.undo.find(({ possible }) => possible);
  const on = scanner.camera.status === "on";
  const undo = step && (() => void takeBack(client, step.id, `Undone: ${step.summary}`));
  const more = latest && (() => oneMore(latest));
  const pause = on ? () => scanner.pause(!settings.paused) : undefined;
  useKeys({ " ": pause, f: more, z: undo });

  return (
    <Page title="Scan" bare actions={<NewCards settings={settings} target={target} onChange={changeSettings} />}>
      <div className="scan-page">
        <div className="scan-left">
          <CameraView
            scanner={scanner} video={video} library={target.library} rotation={settings.rotation} sound={settings.sound}
            onSound={(sound) => changeSettings({ sound })} onSettings={() => setSettingsOpen(true)}
          />
          <div className="scan-buttons">
            <Button disabled={!pause} onClick={pause}><Icon name={settings.paused ? "play" : PAUSE} />{settings.paused ? "Go on" : "Pause"} <kbd>Space</kbd></Button>
            <Button disabled={!more} busy={copy.busy || again.busy} onClick={more} data-tip={latest?.name ?? undefined}><Icon name="copies" /><span>One more<span className="scan-wide"> copy</span></span> <kbd>F</kbd></Button>
            <Button look="quiet" disabled={!undo} onClick={undo} data-tip={step?.summary}><Icon name="undo" />Undo <kbd>Z</kbd></Button>
            <Button look="quiet" disabled={!on} onClick={scanner.takePicture}><Icon name="camera" />Take picture</Button>
          </div>
          <div className="scan-notes">
            <NotSavedNote change={copy} />
            <NotSavedNote change={again} />
            <NotSavedNote change={edition} />
            {counts.asks_edition > 0 && (
              <Note kind="warn" action={<span className="scan-choice"><Button small busy={edition.busy} onClick={() => edition.run(true)}>1st Edition</Button><Button small busy={edition.busy} onClick={() => edition.run(false)}>Unlimited</Button></span>}>
                <b>Which edition are these cards?</b> Asked once. A card that looks different goes to Review.
              </Note>
            )}
            {counts.needs_review > 0 && (
              <Note kind="warn" action={<ButtonLink look="quiet" small to="/review">Review</ButtonLink>}>
                <b>{cardsOf(counts.needs_review)} {counts.needs_review === 1 ? "needs" : "need"} a second look.</b> Keep scanning, {counts.needs_review === 1 ? "it waits" : "they wait"} in Review.
              </Note>
            )}
            <Pictures session={session} />
          </div>
        </div>
        <SessionPanel session={session} items={items} target={target} scanner={scanner} onSettings={changeSettings} />
      </div>
      <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} title="Scan settings" actions={<Button look="main" onClick={() => setSettingsOpen(false)}>Done</Button>}>
        <ScanSettings settings={settings} scanner={scanner} onChange={changeSettings} />
      </Dialog>
    </Page>
  );
}

interface PanelProps {
  session: ScanSession;
  items: Item[];
  target: Target;
  scanner: Scanner;
  onSettings: ReturnType<typeof useSettings>;
}

function SessionPanel({ session, items, target, scanner, onSettings }: PanelProps) {
  const [changing, setChanging] = useState<readonly Item[]>();
  const save = useSave();
  const clear = useClear();
  const remove = useItemsChange();
  const newestFirst = useMemo(() => items.toReversed(), [items]);
  const ready = useMemo(() => items.filter(({ state }) => state === "ready"), [items]);
  const { library } = target;
  const value = useMemo(() => valueOf(ready, (item) => priceOf(library, item)), [ready, library]);
  const more = items.length - RECENT;
  return (
    <section className="scan-session" aria-labelledby="scan-session">
      <div className="scan-session-head">
        <h2 id="scan-session">This session</h2>
        {items.length > 0 && (
          <MenuButton
            label="Session" entries={[
              { label: "Find, sort and select", icon: "list", to: "/scan/session" },
              { label: "Export", hint: "A file with all cards", icon: "download", onSelect: () => void exportSession() },
              { label: "Clear", hint: "Open questions stay in Review", icon: "trash", danger: true, disabled: ready.length === 0, onSelect: () => clear.run({ count: ready.length }) },
            ]}
          />
        )}
        {ready.length > 0 && (value ? <Figures totals={{ rows: ready.length, cards: ready.length, printings: ready.length, copies: ready.length, value }} /> : <Bone className="scan-figures-bone" />)}
      </div>
      <NotSavedNote change={clear} />
      <NotSavedNote change={remove} />
      {items.length === 0 ? <p className="scan-none">Scanned cards appear here. They are in your collection only after you save them.</p> : (
        <Recent items={newestFirst.slice(0, RECENT)} library={library} onChange={(item) => setChanging([item])} onRemove={(item) => remove.run({ action: "remove", items: seen([item]) })} />
      )}
      {more > 0 && <ButtonLink look="quiet" small to="/scan/session">{more} more</ButtonLink>}
      <SaveCards save={save} session={session} ready={ready} target={target} />
      <div className="scan-folds">
        <Fold title={<>Scan settings <small>camera, sound, next slot</small></>}><ScanSettings settings={session.settings} scanner={scanner} onChange={onSettings} /></Fold>
        <Diagnostics session={session} scanner={scanner} />
      </div>
      <ChangeDialog items={changing} library={library} onClose={() => setChanging(undefined)} />
    </section>
  );
}

function Recent({ items, library, onChange, onRemove }: { items: Item[]; library: Library | undefined; onChange: (item: Item) => void; onRemove: (item: Item) => void }) {
  const now = useNow(1000);
  return (
    <div className="scan-recent">
      <List label="Scanned last">
        {items.map((item) => (
          <Row
            key={item.id} before={<ItemThumb item={item} />} title={item.name ?? "Not recognized"} tip={itemWords(item)} onOpen={() => onChange(item)}
            detail={<><ItemPrinting item={item} library={library} /> <ItemMarks item={item} library={library} /></>}
            figure={<ItemState item={item} now={now} />}
            actions={
              <MenuButton
                label={`More for ${item.name ?? "this card"}`} entries={[
                  { label: "Change printing or rarity", icon: "edit", onSelect: () => onChange(item) },
                  ...(item.state === "needs_review" ? [{ label: "Answer in Review", icon: "check" as const, to: `/review?card=${item.id}` }] : []),
                  { label: "Remove", icon: "trash", danger: true, onSelect: () => onRemove(item) },
                ]}
              />
            }
          />
        ))}
      </List>
    </div>
  );
}

function ItemState({ item, now }: { item: Item; now: number }) {
  const doubt = doubtOf(item);
  return doubt ? <span className="scan-doubt">{item.state === "reading" ? <span className="spin" aria-hidden="true" /> : <Icon name="warning" />}<small>{doubt}</small></span> : <small>{ago(item.created_at, now)}</small>;
}
