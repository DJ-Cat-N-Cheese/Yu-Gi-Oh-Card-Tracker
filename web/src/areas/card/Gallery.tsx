import "./gallery.css";

import { type ReactNode, useState } from "react";

import { cardPicture } from "../../data/addresses";
import { stacksOfCard } from "../../data/copies";
import { printingOfCatalog, printingOfStack } from "../../data/exactPrinting";
import { copiesOf, groupOf, type Library, traitsOf } from "../../data/library";
import { type CardPictures, type CardScan, type ExactPrinting, gallery, openingPicture, type Picture } from "../../data/query/pictures";
import { Button, IconButton } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { PictureWindow } from "../../ui/PictureWindow";
import { BigPicture, largeOf, PrintingWords, Strip } from "./PictureParts";
import { departedOn, pictureId, POOR, scanDate, stackOfScan, useCardPictures } from "./pictures";
import { ScanViewer } from "./ScanViewer";

export interface GalleryProps {
  library: Library;
  card: number;
  file: string | undefined;
  /** The printing the page was opened with or that was chosen; undefined: the card as such, with all its pictures. */
  printing?: number | undefined;
  /** The stack that was chosen in "My copies". Otherwise the first one of the printing. */
  stack?: number | undefined;
  /** Of the page, because its buttons stand below: another printing makes the gallery anew, but nothing waits a second time. */
  answer: ReturnType<typeof useCardPictures>;
  /** Another artwork was chosen that has a printing. */
  onPrinting: (printing: number) => void;
  /** Stands beside the picture on a phone only. */
  beside?: ReactNode;
}

/**
 * The pictures of a card. The catalog picture opens, never a scan. With a printing chosen, everything here is of
 * exactly this printing.
 */
export function Gallery(props: GalleryProps) {
  const { library, card, printing, stack } = props;
  const chosen = exactPrinting(library, printing, stack);
  // Another printing starts again with its catalog picture.
  return <Pictures key={JSON.stringify([card, chosen])} {...props} chosen={chosen} />;
}

function exactPrinting(library: Library, printing: number | undefined, stack: number | undefined): ExactPrinting | undefined {
  if (stack !== undefined) return printingOfStack(library, stack);
  if (printing === undefined || printing < 0) return undefined;
  const owned = [...groupOf(library.stacksOfPrinting, printing)].find((one) => library.stacks.quantity[one]! > 0);
  return owned === undefined ? printingOfCatalog(library, printing) : printingOfStack(library, owned);
}

/** Until the server has answered: what the catalog in the browser knows. */
function fromCatalog(library: Library, card: number): CardPictures {
  const { id, images } = library.cards;
  return { card_id: id[card]!, catalog: images[card]!.map((picture_id) => ({ picture_id, photo: false })), real: [], confirmed: [], scans: [], open_scans: 0, deleted_scans: [] };
}

function Pictures({ library, card, file, chosen, onPrinting, beside, answer }: GalleryProps & { chosen: ExactPrinting | undefined }) {
  const { cards } = library;
  const name = cards.name[card]!;
  const { data, isError, refetch, arrived, isLate } = answer;
  const pictures = data ?? fromCatalog(library, card);
  const shown = gallery(pictures, chosen);
  const [picked, setPicked] = useState<string>();
  const [artwork, setArtwork] = useState<number>();
  const [large, setLarge] = useState(false);
  const [near, setNear] = useState(false);
  const opening = openingPicture(pictures, chosen);
  const active: Picture = artwork !== undefined
    ? { ...catalogPicture(pictures, artwork) }
    : (shown.find((one) => pictureId(one) === picked) ?? shown[0]!);
  const strip = chosen ? shown : shown.filter((one, index) => index === 0 || one.kind !== "catalog"); // artworks have a row of their own
  const scan = active.kind === "scan" ? pictures.scans.find(({ scan_id: id }) => id === active.scan) : undefined;
  const pick = (picture: Picture) => {
    setArtwork(undefined);
    setPicked(pictureId(picture));
  };

  return (
    <div className="card-gallery">
      <figure>
        <BigPicture key={pictureId(active)} picture={active} name={name} onOpen={() => setNear(true)} />
        <div className="card-gallery-beside">
          {beside}
          <figcaption>
            <div>{scan ? <ScanCaption library={library} card={card} file={file} scan={scan} /> : <PictureCaption picture={active} library={library} />}</div>
            <IconButton icon="expand" label="Enlarge" look="quiet" onClick={() => setLarge(true)} />
          </figcaption>
        </div>
      </figure>

      <div className={isLate ? "card-gallery-late" : "card-gallery-more"}>
        {chosen && strip.length > 1 ? <p className="card-gallery-of">Pictures of <PrintingWords library={library} printing={chosen} /></p> : null}
        <Strip library={library} pictures={strip} scans={pictures.scans} active={artwork === undefined ? pictureId(active) : undefined} named={!chosen} onPick={pick} />
        {isLate && !data && !isError && <p className="small">Your scans are still loading.</p>}
        {isError && !data && <p className="small card-gallery-failed">Your scans could not be loaded. <Button small onClick={() => void refetch()}>Try again</Button></p>}
        {pictures.open_scans > 0 && (
          <p className="small"><Link to="/review">{pictures.open_scans === 1 ? "1 scan waits" : `${pictures.open_scans} scans wait`} in Review</Link> for its printing.</p>
        )}
      </div>

      <Artworks
        library={library}
        card={card}
        images={arrived ? pictures.catalog.map(({ picture_id: id }) => id) : []}
        active={active.kind === "catalog" ? active.picture : opening}
        onPick={(image) => {
          const printing = printingWithArtwork(library, card, image);
          if (printing === undefined || !chosen) setArtwork(image);
          else onPrinting(printing);
        }}
      />
      <PictureWindow
        title={name}
        pictures={[active, ...(scan ? shown.filter(({ kind }) => kind === "catalog").slice(0, 1) : [])].map((one) => largeOf(one, name))}
        at={near ? 0 : undefined}
        onClose={() => setNear(false)}
      />
      <ScanViewer
        open={large}
        onClose={() => setLarge(false)}
        library={library}
        card={card}
        file={file}
        pictures={pictures}
        shown={artwork === undefined ? shown : [active, ...shown.filter((one) => pictureId(one) !== pictureId(active))]}
        active={active}
        onPick={pick}
      />
    </div>
  );
}

function catalogPicture(pictures: CardPictures, id: number): Picture {
  const known = pictures.catalog.find((one) => one.picture_id === id);
  return { kind: "catalog", picture: id, source: known?.source ?? null, page: known?.page ?? null, credit: known?.credit ?? null, photo: known?.photo ?? false, shows: known?.shows ?? null };
}

/** A printing with this artwork, one that is owned first. */
function printingWithArtwork(library: Library, card: number, image: number): number | undefined {
  const main = library.cards.images[card]![0];
  const all = [...groupOf(library.printingsOfCard, card)].filter((printing) => (library.printings.image[printing] ?? main) === image);
  return all.find((printing) => copiesOf(library, printing) > 0) ?? all[0];
}

function PictureCaption({ picture, library }: { picture: Picture; library: Library }) {
  if (picture.kind === "real") {
    return (
      <>
        <b>Real picture of this printing</b>
        <small><PrintingWords library={library} printing={picture.printing} /></small>
      </>
    );
  }
  if (picture.kind !== "catalog") return null;
  const credit = [picture.source, picture.credit].filter(Boolean).join(", ");
  return (
    <>
      <b>{picture.photo ? "Photo of a printed card" : "Catalog picture"}</b>
      {picture.photo && <small>{picture.shows ? <PrintingWords library={library} printing={picture.shows} /> : "Printing not known"}</small>}
      {credit && <small>{picture.page ? <a href={picture.page} target="_blank" rel="noreferrer">{credit}</a> : credit}</small>}
    </>
  );
}

/** Which card a scan shows and when it was made: code, rarity, language, condition, date. */
function ScanCaption({ library, card, file, scan }: { library: Library; card: number; file: string | undefined; scan: CardScan }) {
  const stack = stackOfScan(library, file, scan, stacksOfCard(library, card));
  const traits = stack === undefined ? undefined : traitsOf(library, stack);
  const language = library.vocabulary.languages.find(({ id }) => id === scan.printing?.language)?.label;
  return (
    <>
      <b><Icon name="camera" /> Your card</b>
      <small>{scan.printing && <PrintingWords library={library} printing={scan.printing} />}</small>
      <small>{[language, traits?.condition.label].filter(Boolean).join(", ")}</small>
      {departedOn(scan) && <small className="card-gallery-departed">{departedOn(scan)}</small>}
      {scan.quality === "poor" && <small className="card-gallery-poor"><Icon name="warning" /> {POOR[scan.quality_reason ?? ""] ?? "Hard to read"}</small>}
      <small>{scanDate(scan)}</small>
    </>
  );
}

const FIRST_ARTWORKS = 4;

/** Every artwork, those the owner has first. */
function Artworks({ library, card, images, active, onPick }: { library: Library; card: number; images: number[]; active: number; onPick: (image: number) => void }) {
  const [all, setAll] = useState(false);
  if (images.length < 2) return null;
  const main = images[0]!;
  const owned = new Set(stacksOfCard(library, card).filter((stack) => library.stacks.quantity[stack]! > 0).map((stack) => library.printings.image[library.stacks.printing[stack]!] ?? main));
  const numbered = images.map((image, index) => ({ image, number: index + 1, owned: owned.has(image) }));
  const sorted = [...numbered.filter((one) => one.owned), ...numbered.filter((one) => !one.owned)];
  const place = sorted.findIndex(({ image }) => image === active);
  const visible = all || place >= FIRST_ARTWORKS ? sorted : sorted.slice(0, FIRST_ARTWORKS);
  return (
    <section aria-label="Artworks">
      <p className="small">Artworks <span className="sr">owned: </span><span aria-hidden="true">{owned.size} / {images.length}</span><span className="sr">{owned.size} of {images.length}</span></p>
      <div className="card-gallery-artworks">
        {visible.map(({ image, number, owned: mine }) => (
          <button key={image} type="button" aria-pressed={image === active} aria-label={`Artwork ${number}${mine ? "" : ", not owned"}`} data-tip={mine ? undefined : "Not owned"} onClick={() => onPick(image)}>
            <img src={cardPicture(image)} alt="" loading="lazy" className={mine ? undefined : "card-gallery-missing"} />
          </button>
        ))}
      </div>
      {visible.length < sorted.length && <Button small look="quiet" onClick={() => setAll(true)}>Show {sorted.length - visible.length} more</Button>}
    </section>
  );
}
