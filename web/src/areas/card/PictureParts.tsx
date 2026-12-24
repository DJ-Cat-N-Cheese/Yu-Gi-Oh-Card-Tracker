import { type ReactNode, useState } from "react";

import { cardPicture } from "../../data/addresses";
import type { Library } from "../../data/library";
import type { CardScan, ExactPrinting, Picture } from "../../data/query/pictures";
import { SmallPicture } from "../../ui/CatalogPicture";
import { Flag } from "../../ui/Flag";
import { Icon } from "../../ui/Icon";
import type { LargeImage } from "../../ui/PictureWindow";
import { RarityStamp } from "../../ui/Rarity";
import { departed, departedOn, pictureId, POOR, scanDate, scanDay, scanPicture } from "./pictures";

const sourceOf = (picture: Picture, size: "small" | "full"): string =>
  picture.kind === "scan" ? scanPicture(picture.scan, size) : cardPicture(picture.picture, size === "full" ? "large" : "normal");

function altOf(picture: Picture, name: string): string {
  if (picture.kind === "scan") return `Your ${name}, ${picture.printing.set_code}`;
  return picture.kind === "real" ? `${name}, picture of ${picture.printing.set_code}` : name;
}

const NAMES = { catalog: "Catalog", real: "Real picture", scan: "Your card" } as const;
/** The same for the window that shows a picture as large as it can. */
export const largeOf = (picture: Picture, name: string): LargeImage =>
  ({ name: NAMES[picture.kind], alt: altOf(picture, name), address: sourceOf(picture, "full"), small: sourceOf(picture, "small") });

/** The large picture; a press shows it over the whole window. If it is not there yet the small one stands in, and without any the name. */
export function BigPicture({ picture, name, onOpen }: { picture: Picture; name: string; onOpen: () => void }) {
  const [failed, setFailed] = useState(0);
  const address = [sourceOf(picture, "full"), sourceOf(picture, "small")][failed];
  const inside = address
    ? <img key={address} src={address} alt={altOf(picture, name)} draggable={false} style={{ backgroundImage: `url("${sourceOf(picture, "small")}")` }} onError={() => setFailed(failed + 1)} />
    : <span className="card-gallery-none">{name}</span>;
  return <button type="button" className="card-gallery-big grown" aria-label={`Enlarge: ${altOf(picture, name)}`} onClick={onOpen}>{inside}</button>;
}

/** `[flag] LOB-EN001 [UR]`, everything also in words. */
export function PrintingWords({ library, printing }: { library: Library; printing: ExactPrinting }) {
  const rarity = library.rarities.find(({ label }) => label.toLowerCase() === printing.rarity.toLowerCase());
  const language = library.vocabulary.languages.find(({ id }) => id === printing.language);
  return (
    <span className="card-gallery-printing">
      {language && <span data-tip={language.label}><Flag language={language.id} /><span className="sr">{language.label} </span></span>}
      <b>{printing.set_code}</b>
      {rarity ? <RarityStamp rarity={rarity} /> : printing.rarity}
      {printing.first_edition && <span>1st edition</span>}
    </span>
  );
}

interface StripProps {
  library: Library;
  pictures: readonly Picture[];
  scans: readonly CardScan[];
  active: string | undefined;
  /** The pictures are of several printings, so each says which. */
  named: boolean;
  onPick: (picture: Picture) => void;
}

/** The small pictures, more than fit slide sideways. A single one is there already, large. */
export function Strip({ library, pictures, scans, active, named, onPick }: StripProps) {
  if (pictures.length < 2) return null;
  return (
    <div className={named ? "card-gallery-strip card-gallery-strip--named" : "card-gallery-strip"} role="group" aria-label={named ? "Pictures of this card" : "Pictures of this printing"}>
      {pictures.map((picture) => {
        const id = pictureId(picture);
        const scan = picture.kind === "scan" ? scans.find(({ scan_id: one }) => one === picture.scan) : undefined;
        return (
          <button key={id} type="button" aria-pressed={id === active} aria-label={picture.kind === "catalog" ? "Catalog picture" : undefined} onClick={() => onPick(picture)}>
            <span className="card-gallery-small">
              <SmallPicture address={sourceOf(picture, "small")} loading="lazy" />
              {scan?.quality === "poor" && <span className="card-gallery-sign"><Icon name="warning" /></span>}
            </span>
            <StripWords library={library} picture={picture} scan={scan} named={named} />
            {picture.kind !== "catalog" && <span className="sr">{spokenOf(library, picture.printing, scan, named)}</span>}
          </button>
        );
      })}
    </div>
  );
}

function StripWords({ library, picture, scan, named }: { library: Library; picture: Picture; scan: CardScan | undefined; named: boolean }): ReactNode {
  if (picture.kind === "catalog") return <small>Catalog</small>;
  const { set_code: code, language } = picture.printing;
  const rarity = library.rarities.find(({ label }) => label.toLowerCase() === picture.printing.rarity.toLowerCase());
  const flag = language && <Flag language={language} />;
  if (!named) return <small>{flag} {scan ? departed(scan) ?? scanDay(scan) : "Real"}</small>;
  return (
    <>
      <small>{code}</small>
      <small>{flag} {rarity && <RarityStamp rarity={rarity} room="tiny" />}</small>
      <small>{scan ? departed(scan) ?? scanDay(scan) : "Real"}</small>
    </>
  );
}

/** What the small picture does not say in letters. */
function spokenOf(library: Library, { set_code: code, rarity, language, first_edition: first }: ExactPrinting, scan: CardScan | undefined, named: boolean): string {
  const spoken = library.vocabulary.languages.find(({ id }) => id === language)?.label;
  return [
    scan && "your card", scan && departedOn(scan), !named && code, !named && rarity, spoken, first && "1st edition", scan && scanDate(scan),
    scan?.quality === "poor" && (POOR[scan.quality_reason ?? ""] ?? "Hard to read"),
  ].filter(Boolean).join(", ");
}
