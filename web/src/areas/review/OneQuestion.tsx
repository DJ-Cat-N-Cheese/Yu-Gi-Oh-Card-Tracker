import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { ApiError } from "../../api/errors";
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
import { type Answer, type Details, type Field, isOnly, isOnlyCopy, missing, nameOf, neededBy, type Printing, printingAnswer, type Question, type Said } from "./answer";
import { ByHand } from "./ByHand";
import { groupsQuery, useAnswer, useSkip } from "./data";
import { Traits } from "./Traits";

const FIRST = 6;
const SAY: Record<Field, string> = { language: "Say in which language it is printed.", edition: "Say whether it is a 1st Edition.", artwork: "Say which artwork it shows." };

interface OneQuestionProps {
  details: Details;
  /** How many cards wait after this one. */
  after: number;
  onDone: (ids: string[]) => void;
  onDiscard: (items: readonly Question[]) => void;
  discarding: boolean;
}

/** One card, its own picture beside what it could be. One press answers it; what else is open is asked, never guessed. */
export function OneQuestion({ details, after, onDone, onDiscard, discarding }: OneQuestionProps) {
  const { library } = useOpenLibrary();
  const { data: session } = useQuery(sessionQuery);
  const { data: groups } = useQuery(groupsQuery);
  const [said, setSaid] = useState<Said>({});
  const [asked, setAsked] = useState<Field[]>([]);
  const [chosen, setChosen] = useState<Printing>();
  const [all, setAll] = useState(false);
  const [together, setTogether] = useState(false);
  const [byHand, setByHand] = useState(false);
  const place = useRef<HTMLDivElement>(null);
  const answer = useAnswer(onDone);
  const skip = useSkip(onDone);
  const { choices, suggested, pictured } = details;
  const equal = groups?.find(({ items }) => items.length > 1 && items.some(({ id }) => id === details.id));

  useEffect(() => {
    if (asked.length > 0) place.current?.querySelector<HTMLElement>("[data-open] select")?.focus();
  }, [asked]);

  const send = (what: Answer, printing?: Printing) => {
    setChosen(printing);
    const open = missing(details, said, printing);
    setAsked(open);
    if (open.length > 0) return;
    const { quantity, ...rest } = said;
    const items = together && equal ? equal.items.map((item) => ({ ...item, name: details.name })) : [details];
    answer.run({ items, answer: { ...what, ...rest, ...(quantity && quantity > 1 && !together && { quantity }) } });
  };
  const choose = (printing: Printing, image?: number) => send(printingAnswer(printing, choices, image), printing);
  const asks = answer.problem?.error instanceof ApiError ? neededBy(answer.problem.error.code) : undefined;
  const needs = [...new Set([...asked.filter((part) => missing(details, said, chosen).includes(part)), ...(asks ? [asks] : [])])];

  const shown = all ? choices : choices.slice(0, FIRST);
  const onlyCopy = isOnlyCopy(details);
  // A word is enough: these answers have buttons of their own instead of pictures.
  const words: { label: string; run: () => void }[] = onlyCopy
    ? [{ label: "Yes, one more copy", run: () => send({}) }, { label: "No, the same card", run: () => onDiscard([details]) }]
    : isOnly(details, "edition")
      ? [true, false].map((first) => ({ label: first ? "1st Edition" : "Unlimited", run: () => answer.run({ items: [details], answer: { ...rest(said), first_edition: first } }) }))
      : isOnly(details, "language")
        ? languagesFirst(library, [suggested.language, session?.settings.defaults.language]).map(({ id, label }) => ({ label, run: () => answer.run({ items: [details], answer: { ...rest(said), language: id } }) }))
        : [];
  const pictures = words.length === 0;
  const inPlace = pictures && choices.length === 0; // nothing to choose from: searching is the answer
  // The catalog often names no artwork for a printing; then it is the one the scanner saw, unless that is the question.
  const seenImage = details.open.includes("artwork") ? null : details.image_id;
  const hand = <ByHand details={details} library={library} busy={answer.busy} onChoose={choose} onSend={send} />;
  const actions = pictures ? (asks === "artwork" ? [] : shown.map((printing) => () => choose(printing))) : words.map(({ run }) => run);
  const skipped = details.status === "skipped";
  useKeys({
    s: skipped ? undefined : () => skip.run(details),
    ...Object.fromEntries(actions.slice(0, 9).map((run, index) => [`${index + 1}`, run])),
  });

  return (
    <>
      <div>
        <h2 className="review-asks">{details.asks.text}</h2>
        <p className="small">
          {details.name ? `${details.name}.` : "The scanner could not name this card."}
          {details.read_code && ` It reads ${details.read_code}, which the catalog does not have.`}
          {after > 0 && ` ${after} more after this one.`}
        </p>
      </div>
      <div ref={place}>
        <Traits details={details} said={said} needs={needs} words={!pictures} library={library} onSay={(next) => setSaid({ ...said, ...next })} />
      </div>
      {needs.length > 0 && <p className="field-error" role="status"><Icon name="warning" />{needs.map((part) => SAY[part]).join(" ")} Then choose again.</p>}
      {equal && !together && equal.items.length > 1 && pictures && details.question !== "possible_copy" && (
        <CheckBox label={`The same answer for all ${equal.items.length} of this card`} checked={together} onChange={({ target }) => setTogether(target.checked)} />
      )}
      {together && equal && <CheckBox label={`The same answer for all ${equal.items.length} of this card`} checked={together} onChange={({ target }) => setTogether(target.checked)} />}
      <div className="review-compare">
        <OwnPicture details={details} />
        {pictured && <Picture address={pictured.card_url ?? pictured.frame_url} name="Scanned before" />}
        {inPlace && asks !== "artwork" ? <div className="review-words">{hand}</div> : pictures ? (
          <ul className="review-choices" aria-label="What it could be">
            {asks === "artwork" && chosen ? artworksOf(library, chosen.card_id).map((image, index) => (
              <li key={image}><img src={cardPicture(image)} alt="" /><b>Artwork {index + 1}</b><Button small onClick={() => choose(chosen, image)}>This one</Button></li>
            )) : shown.map((printing, index) => {
              const image = printing.image_id ?? seenImage;
              const best = printing.id === suggested.choice_id;
              const rarity = rarityOf(library, printing.rarity);
              const name = nameOf(printing, choices);
              return (
                <li key={printing.id} className={printing.id === chosen?.id ? "review-chosen" : ""}>
                  {image === null ? <span className="review-none"><Icon name="cards" /></span> : <img src={cardPicture(image)} alt="" />}
                  <b>{name}</b>
                  <span className="review-printing">{printing.set_code} {rarity && <RarityStamp rarity={rarity} />}</span>
                  {printing.source === "region" && <small>Known from another language</small>}
                  <Button {...(best && { look: "main" as const })} small busy={answer.busy && printing.id === chosen?.id} onClick={() => choose(printing)}>This one <span className="sr">{name}, {printing.set_code}</span>{index < 9 && <kbd>{index + 1}</kbd>}</Button>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="review-words">
            {words.map(({ label, run }, index) => <Button key={label} busy={answer.busy} onClick={run}>{label} {index < 9 && <kbd>{index + 1}</kbd>}</Button>)}
          </div>
        )}
      </div>
      <NotSavedNote change={answer} />
      <NotSavedNote change={skip} />
      <div className="review-actions">
        {!skipped && <Button busy={skip.busy} onClick={() => skip.run(details)}>Skip <kbd>S</kbd></Button>}
        <Button look="danger" busy={discarding} onClick={() => onDiscard([details])}>Discard</Button>
        {choices.length > shown.length && <Button look="quiet" onClick={() => setAll(true)}>Show all {choices.length}</Button>}
        {!byHand && !inPlace && <Button look="quiet" onClick={() => setByHand(true)}>None of these</Button>}
      </div>
      <div className="review-folds">
        {!inPlace && <Fold key={`${byHand}`} title={<>Search by hand <small>card, set code, rarity</small></>} open={byHand}>{hand}</Fold>}
        <Fold title={<>How this was recognized <small>{details.evidence.length > 0 ? `by ${details.evidence.map((one) => EVIDENCE[one] ?? one).join(", ")}` : "nothing was clear"}</small></>}>
          <Recognized details={details} />
        </Fold>
      </div>
    </>
  );
}

const EVIDENCE: Record<string, string> = { name: "name", artwork: "artwork", set_code: "set code" };
const PARTS: Record<string, string> = { card: "Card", printing: "Set code", rarity: "Rarity", artwork: "Artwork", language: "Language", edition: "Edition" };

const rest = ({ language: _language, first_edition: _edition, quantity, ...more }: Said): Answer => ({ ...more, ...(quantity && quantity > 1 && { quantity }) });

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
