import "./scan.css";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import { openingQuery, openingsQuery } from "../../data/openings";
import { cardsOf, type Item, itemsQuery, type ScanSession, sessionQuery, useEditionForAll, useUndoHere } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { SelectionBar } from "../../ui/SelectionBar";
import { useArrived } from "../../ui/useArrived";
import { useKeys } from "../../ui/useKeys";
import { CameraView } from "./CameraView";
import { priceOf, seen, useAgree, type SettingsChange, useClear, useSave, useItemsChange, useOneMore, useSameAgain, useSettings, useTakeAgain, useTakeOut } from "./data";
import { DeleteAll } from "./DeleteAll";
import { exportSession } from "./export";
import { PAUSE } from "./icons";
import { FromDialog } from "./FromDialog";
import { ChangeDialog } from "./ItemDialog";
import { isSameAgain } from "./line";
import { valueOf } from "./list";
import { NewCards } from "./NewCards";
import { Pictures } from "./Pictures";
import { useIdleHome } from "./useIdleHome";
import { ProductPanel } from "./ProductPanel";
import { SaveCards } from "./SaveCards";
import { ScanSettings } from "./ScanSettings";
import { usePauseKey } from "./usePauseKey";
import { SessionList, useWaiting } from "./SessionList";
import { type Scanner, useScanner } from "./useScanner";
import { type Target, useTarget } from "./useTarget";

const BONES = 6;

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
          <LoadingRows label="Loading the session" count={BONES} />
        </div>
      </Page>
    );
  }
  return <Scan session={session.data} items={items.data} />;
}

function Scan({ session, items }: { session: ScanSession; items: Item[] }) {
  const target = useTarget();
  const changeSettings = useSettings();
  const video = useRef<HTMLVideoElement>(null);
  const copy = useOneMore();
  const again = useSameAgain();
  const edition = useEditionForAll();
  const oneMore = (item: Item & { again?: string | null }) => (isSameAgain(item) ? again : copy).run(item);
  const scanner = useScanner(video, oneMore);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const { settings, counts } = session;

  const newest = items.at(-1);
  const latest = newest?.state === "reading" ? undefined : newest;
  const { undo, tip } = useUndoHere(session, "scan");
  const on = scanner.camera.status === "on";
  // Not while a card lies there that is not known yet: it would add the one before.
  const more = latest && !scanner.unknown ? () => oneMore(latest) : undefined;
  const pause = on ? () => scanner.pause(!settings.paused) : undefined;
  usePauseKey(pause);
  useIdleHome(on && settings.hands_free && !settings.paused);
  useKeys({ " ": pause, f: more, z: undo });

  return (
    <Page title="Scan" bare actions={<NewCards settings={settings} target={target} onChange={changeSettings} />}>
      <div className="scan-page">
        <div className="scan-left">
          <CameraView
            scanner={scanner} video={video} library={target.library} rotation={settings.rotation} sound={settings.sound}
            onSound={(sound) => changeSettings({ sound })} onSettings={() => setSettingsOpen(true)}
          />
          {/* Next to the picture until it is answered: it is about every card that follows. */}
          <div className="scan-edition">
            <NotSavedNote change={edition} />
            {counts.asks_edition > 0 && (
              <Note kind="warn" action={<span className="scan-choice"><Button small busy={edition.busy} onClick={() => edition.run(true)}>1st Edition</Button><Button small busy={edition.busy} onClick={() => edition.run(false)}>Unlimited</Button><Button small busy={edition.busy} onClick={() => edition.run("mixed")}>Mixed</Button></span>}>
                <b>Which edition are these cards?</b>
              </Note>
            )}
          </div>
          <div className="scan-buttons">
            <Button disabled={!pause} onClick={pause}><Icon name={settings.paused ? "play" : PAUSE} />{settings.paused ? "Go on" : "Pause"} <kbd>Space</kbd></Button>
            <Button disabled={!more} busy={copy.busy || again.busy} onClick={more} data-tip={latest?.name ?? undefined}><Icon name="copies" /><span>One more<span className="scan-wide"> copy</span></span> <kbd>F</kbd></Button>
            <Button look="quiet" disabled={!undo} onClick={undo} data-tip={tip}><Icon name="undo" />Undo <kbd>Z</kbd></Button>
            <Button look="quiet" disabled={!on} onClick={scanner.takePicture}><Icon name="camera" />Take picture</Button>
          </div>
          <div className="scan-notes">
            <NotSavedNote change={copy} />
            <NotSavedNote change={again} />
            <Pictures session={session} />
          </div>
        </div>
        <SessionPanel session={session} items={items} target={target} onSettings={changeSettings} joined={scanner.joined} onAgain={scanner.again} onOneMore={copy.run} />
      </div>
      <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} title="Scan settings" actions={<Button look="main" onClick={() => setSettingsOpen(false)}>Done</Button>}>
        <ScanSettings session={session} scanner={scanner} onChange={changeSettings} />
      </Dialog>
    </Page>
  );
}

interface PanelProps {
  session: ScanSession;
  items: Item[];
  target: Target;
  onSettings: (change: SettingsChange) => void;
  joined: Scanner["joined"];
  /** The card is taken once more; its line is gone. */
  onAgain: (item: Item) => void;
  onOneMore: (item: Item & { again?: string | null }) => void;
}

function SessionPanel({ session, items, target, onSettings, joined, onAgain, onOneMore }: PanelProps) {
  const [changing, setChanging] = useState<readonly Item[]>();
  const save = useSave();
  const clear = useClear();
  const [asking, setAsking] = useState<readonly Item[]>();
  const [ticked, setTicked] = useState<ReadonlySet<string>>(); // only while somebody selects
  const stopSelecting = () => setTicked(undefined);
  const remove = useItemsChange();
  const removeTicked = useItemsChange(stopSelecting);
  const takeOut = useTakeOut();
  const agree = useAgree();
  const again = useTakeAgain(onAgain);
  const removeOne = (item: Item) => (item.filed ? takeOut.run(item) : remove.run({ action: "remove", items: seen([item]) }));
  const ready = useMemo(() => items.filter(({ state }) => state === "ready"), [items]);
  const unsaved = useMemo(() => items.filter(({ filed }) => !filed), [items]);
  const chosen = ticked ? unsaved.filter(({ id }) => ticked.has(id)) : [];
  const tick = ({ id }: Item) => setTicked((before) => {
    const next = new Set(before);
    if (!next.delete(id)) next.add(id);
    return next;
  });
  const { library } = target;
  // Above the cards stands what they are scanned into.
  const { scanning_into: into } = session.products;
  const openings = useQuery(openingsQuery);
  const opening = useQuery({ ...openingQuery(into ?? ""), enabled: into !== null });
  const arrived = useArrived(!target.arrived, openings.isLoading, opening.isLoading);
  const value = useMemo(() => valueOf(ready, (item) => priceOf(library, item)), [ready, library]);
  const count = items.length + useWaiting(items).length;
  const cleared = items.filter(({ state }) => state === "ready" || state === "saved").length;
  if (!arrived) return <LoadingRows label="Loading the session" count={BONES} />;
  return (
    <section className="scan-session" aria-labelledby="scan-session">
      <ProductPanel session={session} items={items} onSettings={onSettings} />
      <div className="scan-session-head">
        <h2 id="scan-session">This session {count > 0 && <small className="scan-count">{cardsOf(count)}</small>}</h2>
        {items.length > 0 && (
          <MenuButton
            label="Session" entries={[
              { label: "Find, sort and select", icon: "list", to: "/scan/session" },
              { label: "Export", hint: "A file with all cards", icon: "download", onSelect: () => void exportSession() },
              { label: "Clear", hint: session.products.filed > 0 ? "Saved cards stay in the collection" : "Open questions stay in Review", icon: "trash", danger: true, disabled: cleared === 0, onSelect: () => clear.run({ count: cleared }) },
            ]}
          />
        )}
        {ready.length > 0 && (value ? <Figures totals={{ copies: ready.length, value }} /> : <Bone className="scan-figures-bone" />)}
      </div>
      <NotSavedNote change={clear} />
      <NotSavedNote change={remove} />
      <NotSavedNote change={removeTicked} />
      <NotSavedNote change={takeOut} />
      <NotSavedNote change={agree} />
      <NotSavedNote change={again} />
      {items.length > 0 && (
        <div className="scan-select">
          {unsaved.length > 0 && (
            <>
              <Button look="quiet" small onClick={() => setTicked(new Set(unsaved.map(({ id }) => id)))}>Select all {unsaved.length}</Button>
              <Button look="quiet" small aria-pressed={ticked !== undefined} onClick={() => setTicked(ticked ? undefined : new Set())}>{ticked ? "Done" : "Select"}</Button>
            </>
          )}
          <DeleteAll items={items} clear={clear} onDelete={stopSelecting} />
        </div>
      )}
      {count === 0 ? <p className="scan-none">Scanned cards wait here until you save them.</p> : (
        <SessionList
          items={items} library={library} joined={joined} onChange={(item) => setChanging([item])} onRemove={removeOne}
          onAgain={again.run} ticked={ticked} onTick={tick}
          onFrom={(item) => setAsking([item])} onAgree={agree.run} onOneMore={onOneMore}
        />
      )}
      {chosen.length === 0 && <SaveCards save={save} session={session} ready={ready} target={target} />}
      <SelectionBar count={chosen.length} onClear={stopSelecting}>
        <Button look="danger" busy={removeTicked.busy} onClick={() => removeTicked.run({ action: "remove", items: seen(chosen) })}>Remove</Button>
      </SelectionBar>
      <ChangeDialog items={changing} library={library} onClose={() => setChanging(undefined)} />
      <FromDialog items={asking} onClose={() => setAsking(undefined)} />
    </section>
  );
}
