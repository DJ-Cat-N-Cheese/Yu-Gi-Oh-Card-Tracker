import { type ReactNode, useState } from "react";

import { cardPicture } from "../../data/addresses";
import { stacksOfCard } from "../../data/copies";
import type { Library } from "../../data/library";
import type { CardScan, ExactPrinting, Picture } from "../../data/query/pictures";
import { Flag } from "../../ui/Flag";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { RarityStamp } from "../../ui/Rarity";
import { departed, departedOn, pictureId, POOR, scanDate, scanDay, scanPicture } from "./pictures";

const sourceOf = (picture: Picture, size: "small" | "full"): string =>
  picture.kind === "scan" ? scanPicture(picture.scan, size) : cardPicture(picture.picture, size === "full" ? "large" : "normal");

function altOf(picture: Picture, name: string): string {
  if (picture.kind === "scan") return `Your ${name}, ${picture.printing.set_code}`;
  return picture.kind === "real" ? `${name}, picture of ${picture.printing.set_code}` : name;
}

/** The large picture. If it is not there yet the small one stands in, and without any the name. */
export function BigPicture({ picture, name, onOpen }: { picture: Picture; name: string; onOpen?: () => void }) {
  const [failed, setFailed] = useState(0);
  const address = [sourceOf(picture, "full"), sourceOf(picture, "small")][failed];
  const inside = address
    ? <img key={address} src={address} alt={altOf(picture, name)} draggable={false} style={{ backgroundImage: `url("${sourceOf(picture, "small")}")` }} onError={() => setFailed(failed + 1)} />
    : <span className="card-gallery-none">{name}</span>;
  if (!onOpen) return <span className="card-gallery-big">{inside}</span>;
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
  card: number;
  pictures: readonly Picture[];
  scans: readonly CardScan[];
  active: string | undefined;
  /** The pictures are of several printings, so each says which. */
  named: boolean;
  onPick: (picture: Picture) => void;
}

/** The small pictures, more than fit slide sideways. The last place leads to the scanner. */
export function Strip({ library, card, pictures, scans, active, named, onPick }: StripProps) {
  const name = library.cards.name[card]!;
  // Room for the scans of an owned card before they are known: otherwise the buttons below move while somebody presses.
  const isOwned = stacksOfCard(library, card).length > 0;
  return (
    <div className={named ? `card-gallery-strip card-gallery-strip--named${isOwned ? " card-gallery-strip--room" : ""}` : "card-gallery-strip"} role="group" aria-label={named ? "Pictures of this card" : "Pictures of this printing"}>
      {pictures.map((picture) => {
        const id = pictureId(picture);
        const scan = picture.kind === "scan" ? scans.find(({ scan_id: one }) => one === picture.scan) : undefined;
        return (
          <button key={id} type="button" aria-pressed={id === active} aria-label={picture.kind === "catalog" ? "Catalog picture" : undefined} onClick={() => onPick(picture)}>
            <span className="card-gallery-small">
              <img src={sourceOf(picture, "small")} alt="" loading="lazy" />
              {scan?.quality === "poor" && <span className="card-gallery-sign"><Icon name="warning" /></span>}
            </span>
            <StripWords library={library} picture={picture} scan={scan} named={named} />
            {picture.kind !== "catalog" && <span className="sr">{spokenOf(library, picture.printing, scan, named)}</span>}
          </button>
        );
      })}
      <Link to="/scan" aria-label={`Scan ${name}`}>
        <span className="card-gallery-small card-gallery-scan"><Icon name="camera" /></span>
        <small>Scan</small>
      </Link>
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
      <small>{flag} {rarity && <RarityStamp rarity={rarity} />}</small>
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
