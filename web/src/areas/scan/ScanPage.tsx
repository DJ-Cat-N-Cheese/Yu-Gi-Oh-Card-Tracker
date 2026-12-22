import "./scan.css";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import type { Library } from "../../data/library";
import { openingQuery, openingsQuery } from "../../data/openings";
import { type Item, itemsQuery, type ScanSession, sessionQuery, useEditionForAll, useUndoHere } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { useArrived } from "../../ui/useArrived";
import { useKeys } from "../../ui/useKeys";
import { CameraView } from "./CameraView";
import { priceOf, seen, type SettingsChange, useClear, useSave, useItemsChange, useOneMore, useSameAgain, useSettings, useTakeOut } from "./data";
import { exportSession } from "./export";
import { PAUSE } from "./icons";
import { FromDialog } from "./FromDialog";
import { ChangeDialog } from "./ItemDialog";
import { ItemDoubt, ItemMarks, ItemPrinting, ItemProduct, ItemThumb, itemWords } from "./ItemRow";
import { isSameAgain } from "./line";
import { ago, byPack, canSayFrom, doubtOf, packName, valueOf } from "./list";
import { NewCards } from "./NewCards";
import { Pictures } from "./Pictures";
import { useIdleHome } from "./useIdleHome";
import { ProductPanel } from "./ProductPanel";
import { SaveCards } from "./SaveCards";
import { ScanSettings } from "./ScanSettings";
import { useNow } from "./useNow";
import { usePauseKey } from "./usePauseKey";
import { rightClick } from "./rightClick";
import { useScanner } from "./useScanner";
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
        <SessionPanel session={session} items={items} target={target} onSettings={changeSettings} />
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
}

function SessionPanel({ session, items, target, onSettings }: PanelProps) {
  const [changing, setChanging] = useState<readonly Item[]>();
  const save = useSave();
  const clear = useClear();
  const [asking, setAsking] = useState<readonly Item[]>();
  const remove = useItemsChange();
  const takeOut = useTakeOut();
  const newestFirst = useMemo(() => items.toReversed(), [items]);
  const ready = useMemo(() => items.filter(({ state }) => state === "ready"), [items]);
  const { library } = target;
  // Above the cards stands what they are scanned into.
  const { scanning_into: into } = session.products;
  const openings = useQuery(openingsQuery);
  const opening = useQuery({ ...openingQuery(into ?? ""), enabled: into !== null });
  const arrived = useArrived(!target.arrived, openings.isLoading, opening.isLoading);
  const value = useMemo(() => valueOf(ready, (item) => priceOf(library, item)), [ready, library]);
  const more = items.length - RECENT;
  const cleared = items.filter(({ state }) => state === "ready" || state === "saved").length;
  if (!arrived) return <LoadingRows label="Loading the session" count={RECENT} />;
  return (
    <section className="scan-session" aria-labelledby="scan-session">
      <ProductPanel session={session} items={items} onSettings={onSettings} />
      <div className="scan-session-head">
        <h2 id="scan-session">This session</h2>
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
      <NotSavedNote change={takeOut} />
      {items.length === 0 ? <p className="scan-none">Scanned cards wait here until you save them.</p> : (
        <Recent items={newestFirst.slice(0, RECENT)} library={library} onChange={(item) => setChanging([item])} onRemove={(item) => (item.filed ? takeOut.run(item) : remove.run({ action: "remove", items: seen([item]) }))} onFrom={(item) => setAsking([item])} />
      )}
      {more > 0 && <ButtonLink look="quiet" small to="/scan/session">{more} more</ButtonLink>}
      <SaveCards save={save} session={session} ready={ready} target={target} />
      <ChangeDialog items={changing} library={library} onClose={() => setChanging(undefined)} />
      <FromDialog items={asking} onClose={() => setAsking(undefined)} />
    </section>
  );
}

function Recent({ items, library, onChange, onRemove, onFrom }: { items: Item[]; library: Library | undefined; onChange: (item: Item) => void; onRemove: (item: Item) => void; onFrom: (item: Item) => void }) {
  const now = useNow(1000);
  const packs = useMemo(() => byPack(items.map((item) => ({ key: item.id, items: [item] }))), [items]);
  const list = (label: string, some: readonly Item[], inPack: boolean) => (
      <List label={label}>
        {some.map((item) => (
          <Row
            key={item.id} before={<ItemThumb item={item} />} title={item.name ?? "Not recognized"} tip={itemWords(item)} onOpen={() => onChange(item)} mouse={rightClick(() => onRemove(item))}
            detail={<><ItemPrinting item={item} library={library} /> <ItemMarks item={item} library={library} place={item.position !== null} /> <ItemProduct item={item} inPack={inPack} onChange={() => onFrom(item)} /></>}
            figure={<ItemState item={item} now={now} />}
            actions={
              <MenuButton
                label={`More for ${item.name ?? "this card"}`} entries={[
                  { label: "Look and change", icon: "edit", onSelect: () => onChange(item) },
                  ...(item.state === "needs_review" ? [{ label: "Answer in Review", icon: "check" as const, to: `/review?card=${item.id}` }] : []),
                  ...(canSayFrom(item) ? [{ label: "From which product", icon: "sealed" as const, onSelect: () => onFrom(item) }] : []),
                  { label: "Remove", ...(item.filed && { hint: "From the collection too" }), icon: "trash", danger: true, onSelect: () => onRemove(item) },
                ]}
              />
            }
          />
        ))}
      </List>
  );
  return (
    <div className="scan-recent">
      {packs ? (
        <div className="scan-packs">
          {packs.map((pack) => {
            const label = [packName(pack), pack.name].filter(Boolean).join(", ");
            return <section key={pack.key} className="scan-pack" aria-label={label}><h3>{packName(pack)} <small>{pack.name}</small></h3>{list(label, pack.groups.flatMap((group) => group.items), true)}</section>;
          })}
        </div>
      ) : list("Scanned last", items, false)}
    </div>
  );
}

function ItemState({ item, now }: { item: Item; now: number }) {
  return doubtOf(item) ? <ItemDoubt item={item} /> : <small>{ago(item.created_at, now)}</small>;
}
