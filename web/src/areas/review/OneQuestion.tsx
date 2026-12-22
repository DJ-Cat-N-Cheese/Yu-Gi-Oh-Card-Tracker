import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { cardPicture } from "../../data/addresses";
import type { Library } from "../../data/library";
import { useOpenLibrary } from "../../data/openLibrary";
import { rarityOf, sessionQuery } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { RarityStamp } from "../../ui/Rarity";
import { useKeys } from "../../ui/useKeys";
import { type Answer, asksEdition, type Details, type Field, isOnly, isPrintingClear, nameOf, neededBy, type Printing, printingAnswer, type Question, type Said } from "./answer";
import { ByHand } from "./ByHand";
import { type Given, groupsQuery, useAnswer, useSkip } from "./data";
import { Traits } from "./Traits";

const FIRST = 6;
const FOLLOW: Record<Details["open"][number], string> = {
  card: "Which card is this?", printing: "Which set code is printed on it?", rarity: "Which rarity is it?", language: "In which language is it printed?", edition: "Is it a 1st Edition?", artwork: "Which artwork does it show?",
};

/** One more thing to say after the printing was chosen; then the answer is complete. */
interface Follow {
  part: Field;
  first?: string | undefined;
  why?: string | undefined;
}

export interface EditionForAll {
  /** Nothing is said for all yet, so the answer about this card is the first answer for the others. */
  open: boolean;
  /** A mixed pile: every card is asked about on its own. */
  mixed: boolean;
  setMixed: (mixed: boolean) => void;
}

interface OneQuestionProps {
  details: Details;
  edition: EditionForAll;
  /** How many cards wait after this one. */
  after: number;
  onDone: (ids: string[], given?: Given) => void;
  onDiscard: (items: readonly Question[]) => void;
  discarding: boolean;
}

/** One card, its own picture beside what it could be. One press answers it; what else is open is asked, never guessed. */
export function OneQuestion({ details, edition, after, onDone, onDiscard, discarding }: OneQuestionProps) {
  const { library } = useOpenLibrary();
  const { data: session } = useQuery(sessionQuery);
  const { data: groups } = useQuery(groupsQuery);
  const [said, setSaid] = useState<Said>({});
  const [chosen, setChosen] = useState<{ what: Answer; printing?: Printing | undefined }>();
  const [follow, setFollow] = useState<Follow>();
  const [all, setAll] = useState(false);
  const [together, setTogether] = useState(false);
  const [byHand, setByHand] = useState(false);
  const [isCopy, setIsCopy] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const answer = useAnswer(onDone, (error) => setFollow((now) => neededBy(error) ?? now));
  const skip = useSkip(onDone);
  const { choices, suggested, pictured } = details;
  const equal = groups?.find(({ items }) => items.length > 1 && items.some(({ id }) => id === details.id));

  useEffect(() => {
    if (follow) heading.current?.focus({ preventScroll: true }); // the button that was pressed is gone
  }, [follow]);

  // Stands on the page to be checked; the press on the printing confirms it too. Equal cards may differ in it.
  const likely = details.open.includes("edition") && !together ? (suggested.first_edition ?? undefined) : undefined;
  const send = (what: Answer, printing?: Printing, next: Said = said, forAll = false) => {
    const now = asksEdition(details, next) && likely !== undefined ? { ...next, first_edition: likely } : next;
    setSaid(next);
    setChosen({ what, printing });
    if (asksEdition(details, now)) return setFollow({ part: "edition" });
    const { quantity, ...rest } = now;
    const items = together && equal ? equal.items.map((item) => ({ ...item, name: details.name })) : [details];
    answer.run({ items, answer: { ...what, ...rest, ...(quantity && quantity > 1 && !together && { quantity }) }, forAll });
  };
  const choose = (printing: Printing, image?: number) => send(printingAnswer(printing, choices, image), printing);

  const skipped = details.status === "skipped";
  // Whether it counts at all comes first: an answer about the printing must not add a card by the way.
  const asksCopy = details.question === "possible_copy" && !isCopy && !follow;
  const part = asksCopy ? undefined : follow?.part ?? (isOnly(details, "edition") ? "edition" : isOnly(details, "language") ? "language" : undefined);
  const forAll = edition.open && !edition.mixed && !details.from_import && !skipped;
  const sayMore = (more: Said, all_ = false) => send(chosen?.what ?? {}, chosen?.printing, { ...said, ...more }, all_);
  // A word is enough: these answers have buttons of their own instead of pictures.
  const words: { label: string; best?: boolean; run: () => void }[] = asksCopy
    ? [{ label: "Yes, one more copy", run: () => (isPrintingClear(details) ? send({}) : setIsCopy(true)) }, { label: "No, the same card", run: () => onDiscard([details]) }]
    : part === "edition" ? (likely === false ? [false, true] : [true, false]).map((first) => ({ label: first ? "1st Edition" : "Unlimited", best: first === likely, run: () => sayMore({ first_edition: first }, forAll) }))
    : part === "language" ? languagesFirst(library, [follow?.first, suggested.language, session?.settings.defaults.language]).map(({ id, label }) => ({ label, run: () => sayMore({ language: id }) }))
    : [];
  const artworks = part === "artwork" && chosen?.printing ? artworksOf(library, chosen.printing.card_id) : [];
  const pictures = words.length === 0;
  const inPlace = pictures && !follow && choices.length === 0; // nothing to choose from: searching is the answer
  // What is most likely comes first, whatever the order of the catalog.
  const ordered = [...choices.filter(({ id }) => id === suggested.choice_id), ...choices.filter(({ id }) => id !== suggested.choice_id)];
  const shown = all ? ordered : ordered.slice(0, FIRST);
  // The catalog often names no artwork for a printing; then it is the one the scanner saw, unless that is the question.
  const seenImage = details.open.includes("artwork") ? null : details.image_id;
  const hand = <ByHand details={details} library={library} busy={answer.busy} onChoose={choose} onSend={(what, printing) => send(what, printing)} />;
  const back = follow && !answer.busy ? () => {
    setFollow(undefined);
    answer.dismiss();
  } : undefined;
  // Enter takes only what the page itself puts first; without that there is nothing to accept.
  const first = shown[0];
  const accept = !pictures ? words.find(({ best }) => best)?.run : artworks.length === 0 && first && first.id === suggested.choice_id ? () => choose(first) : undefined;
  const actions = !pictures ? words.map(({ run }) => run)
    : artworks.length > 0 ? artworks.map((image) => () => choose(chosen!.printing!, image))
      : shown.map((printing) => () => choose(printing));
  useKeys({
    s: skipped ? undefined : () => skip.run(details),
    Escape: back,
    Enter: inPlace || answer.busy ? undefined : accept,
    Delete: discarding ? undefined : () => onDiscard([details]),
    ...Object.fromEntries(actions.slice(0, 9).map((run, index) => [`${index + 1}`, run])),
  });
  const printing = chosen?.printing;

  return (
    <>
      <div>
        <h2 className="review-asks" ref={heading} tabIndex={-1}>{follow ? FOLLOW[follow.part] : isCopy && details.open[0] ? FOLLOW[details.open[0]] : details.asks.text}</h2>
        <p className="small">
          {details.name ? `${details.name}${follow && printing ? `, ${printing.set_code}, ${printing.rarity}` : ""}.` : follow && printing?.name ? `${printing.name}, ${printing.set_code}, ${printing.rarity}.` : "The scanner could not name this card."}
          {!follow && details.read_code && ` It reads ${details.read_code}, which the catalog does not have.`}
          {part === "edition" && details.looks_first && " It looks like a 1st Edition, but could not be read clearly."}
          {!follow && after > 0 && ` ${after} more after this one.`}
        </p>
      </div>
      {follow?.why && <p className="field-error" role="status"><Icon name="warning" />{follow.why}</p>}
      {!follow && <Traits details={details} said={said} likely={part === "edition" ? undefined : likely} together={together} library={library} onSay={(next) => setSaid({ ...said, ...next })} />}
      {equal && !follow && (pictures || together) && details.question !== "possible_copy" && (
        <CheckBox label={`The same answer for all ${equal.items.length} of this card`} checked={together} onChange={({ target }) => setTogether(target.checked)} />
      )}
      <div className="review-compare">
        <OwnPicture details={details} />
        {pictured && <Picture address={pictured.card_url ?? pictured.frame_url} name="Scanned before" />}
        {inPlace ? <div className="review-words">{hand}</div> : pictures ? (
          <ul className="review-choices" aria-label="What it could be">
            {artworks.length > 0 ? artworks.map((image, index) => (
              <li key={image}>
                <img src={cardPicture(image)} alt="" /><b>Artwork {index + 1}</b>
                <Button small busy={answer.busy} onClick={() => choose(chosen!.printing!, image)}>This one <span className="sr">Artwork {index + 1}</span>{index < 9 && <kbd>{index + 1}</kbd>}</Button>
              </li>
            )) : shown.map((one, index) => {
              const image = one.image_id ?? seenImage;
              const best = one.id === suggested.choice_id;
              const rarity = rarityOf(library, one.rarity);
              const name = nameOf(one, choices);
              return (
                <li key={one.id} className={one.id === printing?.id ? "review-chosen" : ""}>
                  {image === null ? <span className="review-none"><Icon name="cards" /></span> : <img src={cardPicture(image)} alt="" />}
                  <b>{name}</b>
                  <span className="review-printing">{one.set_code} {rarity && <RarityStamp rarity={rarity} />}</span>
                  {one.source === "region" && <small>Known from another language</small>}
                  <Button {...(best && { look: "main" as const })} small busy={answer.busy && one.id === printing?.id} onClick={() => choose(one)}>This one <span className="sr">{name}, {one.set_code}</span>{index < 9 && <kbd>{best ? "Enter" : index + 1}</kbd>}</Button>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="review-words">
            {words.map(({ label, best, run }, index) => <Button key={label} {...(best && { look: "main" as const })} busy={answer.busy} onClick={run}>{label} {index < 9 && <kbd>{best ? "Enter" : index + 1}</kbd>}</Button>)}
            {part === "edition" && forAll && (
              <p className="small">
                For the other cards too. <Button look="quiet" small onClick={() => edition.setMixed(true)}>Only this card</Button>
              </p>
            )}
            {part === "edition" && edition.open && edition.mixed && <p className="small"><Button look="quiet" small onClick={() => edition.setMixed(false)}>Start the other cards with this answer</Button></p>}
          </div>
        )}
      </div>
      {!(follow && neededBy(answer.problem?.error)) && <NotSavedNote change={answer} />}
      <NotSavedNote change={skip} />
      <div className="review-actions">
        {follow && <Button disabled={!back} onClick={back}>Back <kbd>Esc</kbd></Button>}
        {!skipped && <Button busy={skip.busy} onClick={() => skip.run(details)}>Skip <kbd>S</kbd></Button>}
        <Button look="danger" busy={discarding} onClick={() => onDiscard([details])}>Discard <kbd>Del</kbd></Button>
        {!follow && pictures && choices.length > shown.length && <Button look="quiet" onClick={() => setAll(true)}>Show all {choices.length}</Button>}
        {!follow && !byHand && !inPlace && <Button look="quiet" onClick={() => setByHand(true)}>None of these</Button>}
      </div>
      {!follow && (
        <div className="review-folds">
          {!inPlace && <Fold key={`${byHand}`} title={<>Search by hand <small>card, set code, rarity</small></>} open={byHand}>{hand}</Fold>}
          <Fold title={<>How this was recognized <small>{details.evidence.length > 0 ? `by ${details.evidence.map((one) => EVIDENCE[one] ?? one).join(", ")}` : "nothing was clear"}</small></>}>
            <Recognized details={details} />
          </Fold>
        </div>
      )}
    </>
  );
}

const EVIDENCE: Record<string, string> = { name: "name", artwork: "artwork", set_code: "set code" };
const PARTS: Record<string, string> = { card: "Card", printing: "Set code", rarity: "Rarity", artwork: "Artwork", language: "Language", edition: "Edition" };

function artworksOf(library: Library | undefined, card: number): number[] {
  const at = library?.cardOf.get(card);
  return at === undefined ? [] : library!.cards.images[at]!;
}

/** All languages; what the scanner thinks likely and what was used last come first. None is preselected. */
function languagesFirst(library: Library | undefined, first: (string | null | undefined)[]) {
  const all = library?.vocabulary.languages ?? [];
  return [...new Set([...first.flatMap((wanted) => all.find(({ id }) => id === wanted) ?? []), ...all])];
}

function OwnPicture({ details }: { details: Details }) {
  const [large, setLarge] = useState(false);
  const address = details.card_url ?? details.frame_url;
  if (!address) return <div className="review-own"><span className="review-none"><Icon name="camera" /></span><span>No picture of this card</span></div>;
  return (
    <div className="review-own">
      <img src={address} alt="Your card, as it was scanned" />
      <span>Your card <Button look="quiet" small aria-haspopup="dialog" onClick={() => setLarge(true)}>Zoom</Button></span>
      <Dialog open={large} onClose={() => setLarge(false)} title={details.name ?? "Your card"} wide><Zoom address={address} /></Dialog>
    </div>
  );
}

function Picture({ address, name }: { address: string | null; name: string }) {
  return <div className="review-own">{address ? <img src={address} alt={name} /> : <span className="review-none"><Icon name="cards" /></span>}<span>{name}</span></div>;
}

const ZOOMS = [1, 2, 4];
function Zoom({ address }: { address: string }) {
  const [zoom, setZoom] = useState(1);
  return (
    <>
      <div className="review-zoom">{/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- it scrolls */}
        <div tabIndex={0} role="group" aria-label="Picture"><img src={address} alt="Your card, as it was scanned" style={{ width: `${zoom * 100}%` }} /></div>
      </div>
      <Chooser zoom={zoom} onZoom={setZoom} />
    </>
  );
}

function Chooser({ zoom, onZoom }: { zoom: number; onZoom: (zoom: number) => void }) {
  return <div className="review-zooms" role="group" aria-label="Size">{ZOOMS.map((size) => <Button key={size} small aria-pressed={size === zoom} onClick={() => onZoom(size)}>{size}×</Button>)}</div>;
}

function Recognized({ details }: { details: Details }) {
  const values: Record<string, string | null> = {
    card: details.name, printing: details.set_code, rarity: details.rarity, artwork: details.image_id === null ? null : `${details.image_id}`, language: details.language,
    edition: details.first_edition === null ? null : details.first_edition ? "1st Edition" : "Unlimited",
  };
  return (
    <div className="review-how">
      <dl>
        {Object.entries(PARTS).map(([part, name]) => (
          <div key={part}><dt>{name}</dt><dd>{values[part] ?? "Not read"}{values[part] && details.open.some((one) => one === part) && ", not certain"}</dd></div>
        ))}
        {details.read_code && <div><dt>Printed code</dt><dd>{details.read_code}</dd></div>}
        {details.note && <div><dt>Note</dt><dd>{details.note}</dd></div>}
      </dl>
      <div className="review-pictures">
        {details.frame_url && <Picture address={details.frame_url} name="Camera picture" />}
        {details.card_url && <Picture address={details.card_url} name="Straightened" />}
        {details.image_id !== null && <Picture address={cardPicture(details.image_id)} name="Catalog picture" />}
      </div>
    </div>
  );
}
