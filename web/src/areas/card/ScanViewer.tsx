import { type PointerEvent, type ReactNode, useRef, useState } from "react";

import { keyOf } from "../../data/collectionChange";
import { copyWords, stacksOfCard } from "../../data/copies";
import { type Library, traitsOf } from "../../data/library";
import { useFormCollection } from "../../data/openCollection";
import { type CardPictures, type CardScan, type Picture } from "../../data/query/pictures";
import { Button, IconButton } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { RadioList } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { BigPicture, PrintingWords, Strip } from "./PictureParts";
import { MOVE } from "./icons";
import { dayText, departedOn, goneOn, pictureId, POOR, scanDate, scanDownload, scanPicture, stackOfScan, useScanAction } from "./pictures";

interface ViewerProps {
  library: Library;
  card: number;
  file: string | undefined;
  pictures: CardPictures;
  shown: readonly Picture[];
  active: Picture;
  onPick: (picture: Picture) => void;
}

/** One picture as large as the window allows, a scan beside the catalog picture if wanted. */
export function ScanViewer({ open, onClose, ...rest }: ViewerProps & { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title={rest.library.cards.name[rest.card]!} wide="full">
      <Viewer {...rest} onClose={onClose} />
    </Dialog>
  );
}

function Viewer({ library, card, file, pictures, shown, active, onPick, onClose }: ViewerProps & { onClose: () => void }) {
  const name = library.cards.name[card]!;
  const [compare, setCompare] = useState(true);
  const [moving, setMoving] = useState(false);
  const [zoomed, setZoomed] = useState({ id: "", scale: 1 }); // both pictures together, for comparing
  const scale = zoomed.id === pictureId(active) ? zoomed.scale : 1;
  const setScale = (next: number) => setZoomed({ id: pictureId(active), scale: within(next) });
  const place = Math.max(0, shown.findIndex((one) => pictureId(one) === pictureId(active)));
  const step = (by: number) => onPick(shown[(place + by + shown.length) % shown.length]!);
  const scan = active.kind === "scan" ? pictures.scans.find(({ scan_id: id }) => id === active.scan) : undefined;
  const catalog = shown.find((one) => one.kind === "catalog");
  const action = useScanAction((done) => {
    if (done.do === "link") setMoving(false);
    if (done.do === "delete") onPick(shown[0]!);
  });
  return (
    // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the same as the two buttons
    <div
      className="card-viewer"
      role="group"
      aria-label="Pictures"
      onKeyDown={(event) => {
        if (moving || shown.length < 2 || (event.target as HTMLElement).matches("input, .card-zoom-window")) return;
        if (event.key === "ArrowLeft") step(-1);
        if (event.key === "ArrowRight") step(1);
      }}
    >
      <div className="card-viewer-stage">
        {shown.length > 1 && <IconButton icon="back" label="Previous picture" look="quiet" onClick={() => step(-1)} />}
        <div className={scan && compare ? "card-viewer-two" : "card-viewer-one"}>
          <figure>
            <Zoom key={pictureId(active)} scale={scale} onScale={setScale}><BigPicture picture={active} name={name} /></Zoom>
            <figcaption>
              {active.kind === "catalog" && "Catalog picture"}
              {active.kind === "real" && <>Real picture, <PrintingWords library={library} printing={active.printing} /></>}
              {active.kind === "scan" && <><Icon name="camera" /> Your card, <PrintingWords library={library} printing={active.printing} /></>}
            </figcaption>
          </figure>
          {scan && compare && catalog && (
            <figure>
              <Zoom scale={scale} onScale={setScale}><BigPicture picture={catalog} name={name} /></Zoom>
              <figcaption>Catalog picture</figcaption>
            </figure>
          )}
        </div>
        {shown.length > 1 && <IconButton icon="forward" label="Next picture" look="quiet" onClick={() => step(1)} />}
        <span className="card-zoom-buttons">
          <IconButton icon="minus" label="Smaller" disabled={scale <= 1} onClick={() => setScale(scale - 0.5)} />
          <IconButton icon="plus" label="Larger" disabled={scale >= MOST} onClick={() => setScale(scale + 0.5)} />
        </span>
      </div>

      {scan && (
        <div className="card-viewer-side">
          <ScanFacts library={library} card={card} file={file} scan={scan} />
          {moving ? (
            <OtherCopy key={file} library={library} card={card} file={file} scan={scan} action={action} onClose={() => setMoving(false)} />
          ) : (
            <div className="card-viewer-actions">
              <Button aria-pressed={compare} onClick={() => setCompare(!compare)}><Icon name="compare" />Side by side</Button>
              <Button onClick={() => setMoving(true)}><Icon name={MOVE} />Other copy</Button>
              <Link className="btn" to="/scan" onClick={onClose}><Icon name="camera" />Scan again</Link>
              <a className="btn" href={scanDownload(scan.scan_id)} download><Icon name="download" />Save file</a>
              <Button look="danger" busy={action.busy} onClick={() => action.run({ do: "delete", scan })}><Icon name="trash" />Delete</Button>
              <p className="small">{scan.source_file ? "Deleting only hides it. The old file stays." : "A deleted scan is removed for good after 30 days. The copy stays."}</p>
            </div>
          )}
          {!moving && <NotSavedNote change={action} />}
        </div>
      )}
      <div className="card-viewer-strip">
        <span className="small" aria-live="polite">{place + 1} / {shown.length}</span>
        <Strip library={library} card={card} pictures={shown} scans={pictures.scans} active={pictureId(active)} named={false} onPick={onPick} />
      </div>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}

function ScanFacts({ library, card, file, scan }: { library: Library; card: number; file: string | undefined; scan: CardScan }) {
  const stack = stackOfScan(library, file, scan, stacksOfCard(library, card));
  const traits = stack === undefined ? undefined : traitsOf(library, stack);
  const language = library.vocabulary.languages.find(({ id }) => id === scan.printing?.language)?.label;
  return (
    <dl className="card-details">
      <Fact label="Scanned">{scanDate(scan)}</Fact>
      {scan.printing && <Fact label="Printing"><PrintingWords library={library} printing={scan.printing} /></Fact>}
      <Fact label="Copy">{traits ? [language, traits.condition.label].filter(Boolean).join(", ") : departedOn(scan) ?? "Not said which"}</Fact>
      {traits?.storage && <Fact label="Storage">{[traits.storage, traits.position].filter(Boolean).join(" ")}</Fact>}
      {scan.quality === "poor" && <Fact label="Quality">{POOR[scan.quality_reason ?? ""] ?? "Hard to read"}</Fact>}
    </dl>
  );
}

const NONE = "";

/** Which of the owner's copies of this card a scan shows. It may be one of another printing. */
function OtherCopy({ library, card, file: opened, scan, action, onClose }: { library: Library; card: number; file: string | undefined; scan: CardScan; action: ReturnType<typeof useScanAction>; onClose: () => void }) {
  const { file } = useFormCollection(opened);
  const { collection, stacks, rarities, printings } = library;
  const owned = stacksOfCard(library, card).filter((stack) => stacks.quantity[stack]! > 0);
  const words = (stack: number) => `${stacks.code[stack]}, ${rarities[printings.rarity[stacks.printing[stack]!]!]!.label}`;
  const [chosen, setChosen] = useState(scan.link?.file === file && !scan.link?.gone_at ? scan.link!.key : NONE);
  const options = [
    ...(collection ? owned.map((stack) => ({ value: keyOf(collection, stack), label: <>{words(stack)}<small>{copyWords(traitsOf(library, stack))}</small></> })) : []),
    { value: NONE, label: <>No copy<small>The scan stays with the card</small></> },
  ];
  const move = () => {
    const stack = collection && owned.find((one) => keyOf(collection, one) === chosen);
    action.run({ do: "link", scan, file: stack === undefined || !file ? null : file, key: stack === undefined ? null : chosen, to: stack === undefined ? "" : words(stack) });
  };
  return (
    <div className="card-viewer-move">
      <RadioList label="Which copy is on this scan?" value={chosen} options={options} onChange={setChosen} />
      <NotSavedNote change={action} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" busy={action.busy} onClick={move}>Move the scan</Button>
      </div>
    </div>
  );
}

const MOST = 4;
const DOUBLE_TAP = 2.5;
const within = (scale: number): number => Math.min(MOST, Math.max(1, scale));

/** One to four times as large: with two fingers, a double tap or the buttons. What does not fit is scrolled. */
function Zoom({ scale, onScale, children }: { scale: number; onScale: (scale: number) => void; children: ReactNode }) {
  const fingers = useRef(new Map<number, { x: number; y: number }>());
  const start = useRef<{ distance: number; scale: number }>(undefined);
  const distance = () => {
    const [one, other] = [...fingers.current.values()];
    return one && other ? Math.hypot(one.x - other.x, one.y - other.y) : 0;
  };
  const forget = (event: PointerEvent) => {
    fingers.current.delete(event.pointerId);
    start.current = undefined;
  };
  return (
      <div
        className="card-zoom-window"
        {...(scale > 1 && { tabIndex: 0, role: "group", "aria-label": "Enlarged, scroll to see the rest" })}
        onDoubleClick={() => onScale(scale > 1 ? 1 : DOUBLE_TAP)}
        onPointerDown={(event) => {
          fingers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
          if (fingers.current.size === 2) start.current = { distance: distance(), scale };
        }}
        onPointerMove={(event) => {
          if (!fingers.current.has(event.pointerId)) return;
          fingers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
          if (start.current && start.current.distance > 0) onScale((start.current.scale * distance()) / start.current.distance);
        }}
        onPointerUp={forget}
        onPointerCancel={forget}
        onPointerLeave={forget}
      >
        <div style={{ width: `${scale * 100}%` }}>{children}</div>
      </div>
  );
}

/** What was deleted and is still there. Opens from the menu of the card's page. */
export function DeletedScans({ open, onClose, library, scans }: { open: boolean; onClose: () => void; library: Library; scans: readonly CardScan[] }) {
  const action = useScanAction();
  return (
    <Dialog open={open} onClose={onClose} title="Deleted scans">
      {scans.length === 0 ? <p>There is no deleted scan of this card.</p> : (
        <List label="Deleted scans">
          {scans.map((scan) => (
            <Row
              key={scan.scan_id}
              before={<Thumb picture={scanPicture(scan.scan_id, "small")} />}
              title={scan.printing ? <PrintingWords library={library} printing={scan.printing} /> : "Printing not known"}
              detail={scan.source_file ? `Hidden ${dayText(scan.deleted_at!)}` : `Deleted ${dayText(scan.deleted_at!)}, kept until ${goneOn(scan)} or longer`}
              actions={<Button small busy={action.busy} onClick={() => action.run({ do: "bring-back", scan })}>Bring back</Button>}
            />
          ))}
        </List>
      )}
      <NotSavedNote change={action} />
    </Dialog>
  );
}
