import "./question.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";

import type { Library } from "../../data/library";
import { onCard } from "../../data/setCodes";
import { useOpenLibrary } from "../../data/openLibrary";
import { rarityOf, sessionQuery } from "../../data/scan";
import { Button } from "../Button";
import { CheckBox } from "../Field";
import { useFailedPictures } from "../failedPicture";
import { Fold } from "../Fold";
import { Icon } from "../Icon";
import { NotSavedNote } from "../NotSavedNote";
import { type LargeImage, PictureButton, PictureWindow } from "../PictureWindow";
import { RarityStamp } from "../Rarity";
import { useKeys } from "../useKeys";
import { Link } from "../Link";
import { type Answer, asksEdition, type Details, type Field, isOnly, isPrintingClear, nameOf, neededBy, type Printing, printingAnswer, type Question, type Said, type Shown } from "./answer";
import { ByHand } from "./ByHand";
import { CardPictures } from "./CardPictures";
import { CloseUps } from "./CloseUp";
import { type Given, groupsQuery, printingsQuery, useAnswer, useOneMoreCopy } from "./data";
import { MissingArtwork } from "./MissingArtwork";
import { Traits } from "./Traits";
import type { EditionForAll } from "./useQuestion";
import { otherName, picturesOf, type Scanned } from "./pictures";
import { ScannedPicture } from "./ScannedPicture";
import { CatalogPicture } from "../CatalogPicture";

const FIRST = 6;
const UNREAD_FIRST = 12; // no code was read, so the order says little
const FOLLOW: Record<Details["open"][number], string> = {
  card: "Which card is this?", printing: "Which set code is printed on it?", rarity: "Which rarity is it?", language: "In which language is it printed?", edition: "Is it a 1st Edition?", artwork: "Which artwork does it show?",
};

/** One more thing to say after the printing was chosen; then the answer is complete. */
interface Follow {
  part: Field;
  first?: string | undefined;
  why?: string | undefined;
}

/** For the window over the scanned cards: less text, both pictures first, and no list beside it. */
export interface InWindow {
  /** With the storages of the collection the cards go to. */
  library: Library | undefined;
  /** To the same question on the page, where there is more to see. */
  link: ReactNode;
}

export interface OneQuestionProps {
  details: Details;
  /** The cards with the same question, if they are answered as a group. */
  members?: readonly Question[] | undefined;
  /** Answered on this page; the groups of the server follow a moment later. */
  isAnswered: (item: Pick<Question, "id" | "revision">) => boolean;
  edition: EditionForAll;
  /** `step`: what Undo takes back for this answer. */
  onDone: (ids: string[], given?: Given, step?: string | null) => void;
  /** Without it `onDone` is called. */
  /** To the next open card; this one stays open. */
  onNext?: (() => void) | undefined;
  /** `again`: to be scanned once more. */
  onDiscard: (items: readonly Question[], again?: boolean) => void;
  discarding: boolean;
  inWindow?: InWindow | undefined;
}

/** One card, its own picture beside what it could be. One press answers it; what else is open is asked, never guessed. */
export function OneQuestion({ details: latest, members, isAnswered, edition, onDone, onNext, onDiscard, discarding, inWindow }: OneQuestionProps) {
  const { library: open } = useOpenLibrary();
  const library = inWindow ? inWindow.library : open;
  const { data: session } = useQuery(sessionQuery);
  const { data: groups } = useQuery(groupsQuery);
  const [said, setSaid] = useState<Said>({});
  const [chosen, setChosen] = useState<{ what: Answer; printing?: Shown | undefined }>();
  const [follow, setFollow] = useState<Follow>();
  const [all, setAll] = useState(false);
  const [ticked, setTogether] = useState(false);
  const together = ticked || members !== undefined;
  const [byHand, setByHand] = useState(false);
  const [pointed, setPointed] = useState<number>();
  const [looked, setLooked] = useState<number>(); // the picture of a choice, large
  const heading = useRef<HTMLHeadingElement>(null);
  const startAnew = () => {
    setFollow(undefined);
    setChosen(undefined);
    setSaid({});
    setTogether(false);
  };
  const answer = useAnswer(onDone, startAnew, (error) => setFollow((now) => neededBy(error) ?? now), inWindow !== undefined);
  const oneMore = useOneMoreCopy((ids, step) => onDone(ids, undefined, step), inWindow !== undefined);
  // Live news can bring the next question before the reply to "one more copy".
  // Keep the busy question in place until the first press on the new one can count.
  const [previous, setPrevious] = useState(latest);
  const details = oneMore.busy && previous.id === latest.id ? previous : latest;
  if (previous !== details) setPrevious(details);
  const { suggested, pictured } = details;
  const every = useQuery({ ...printingsQuery(details.card_id ?? 0), enabled: details.card_id !== null });
  const more = (every.data ?? []).filter(({ id }) => !details.choices.some((one) => one.id === id));
  // The catalog names most printings in English. The card keeps its language, so the codes are shown as they are on it.
  const language = said.language ?? (!details.open.includes("language") ? details.language : details.suggested.complete ? details.suggested.language : null);
  const regions = library?.vocabulary.regions ?? {};
  const whole = onCard([...details.choices, ...more], language, regions);
  const choices = all ? whole : onCard(details.choices, language, regions);
  const equal = members ? { items: members } : groups?.map(({ items }) => ({ items: items.filter((one) => !isAnswered(one)) })).find(({ items }) => items.length > 1 && items.some(({ id }) => id === details.id));

  useEffect(() => {
    if (follow) heading.current?.focus({ preventScroll: true }); // the button that was pressed is gone
  }, [follow]);

  // Stands on the page to be checked; the press on the printing confirms it too. Equal cards may differ in it. It is
  // there only if it was said for all cards, or if the scanner has a whole answer: then only with that answer.
  const likely = details.open.includes("edition") && !together ? (suggested.first_edition ?? undefined) : undefined;
  const send = (what: Answer, printing?: Shown, next: Said = said, forAll = false) => {
    const isWhole = suggested.complete && printing?.id === suggested.choice_id;
    const now = asksEdition(details, next) && likely !== undefined && (!suggested.complete || isWhole) ? { ...next, first_edition: likely } : next;
    setSaid(next);
    setChosen({ what, printing });
    if (asksEdition(details, now)) return setFollow({ part: "edition" });
    const { quantity, ...rest } = { ...(isWhole && !together && suggested.language && { language: suggested.language }), ...now };
    const items = together && equal ? equal.items.map((item) => ({ ...item, name: details.name })) : [details];
    answer.run({ items, answer: { ...what, ...rest, ...(quantity && quantity > 1 && !together && { quantity }) }, forAll });
  };
  const choose = (printing: Printing, image?: number) => send(printingAnswer(printing, choices, image), printing);

  // Whether it counts at all comes first: an answer about the printing must not add a card by the way.
  const asksCopy = details.question === "possible_copy" && !follow;
  const part = asksCopy ? undefined : follow?.part ?? (isOnly(details, "edition") ? "edition" : isOnly(details, "language") ? "language" : undefined);
  const forAll = edition.open && !edition.mixed && !together && !details.from_import;
  const sayMore = (word: Said, all_ = false) => send(chosen?.what ?? {}, chosen?.printing, { ...said, ...word }, all_);
  // A word is enough: these answers have buttons of their own instead of pictures.
  const words: { label: string; best?: boolean; discards?: boolean; run: () => void }[] = asksCopy
    ? [{ label: members ? `Yes, ${members.length} more copies` : "Yes, one more copy", run: () => (isPrintingClear(details) && (details.open.length === 0 || likely !== undefined) ? send({}) : oneMore.run(members ?? [details])) }, { label: "No, the same card", discards: true, run: () => onDiscard(members ?? [details]) }]
    : part === "edition" ? (likely === false ? [false, true] : [true, false]).map((first) => ({ label: first ? "1st Edition" : "Unlimited", best: first === likely, run: () => sayMore({ first_edition: first }, forAll) }))
    : part === "language" ? languagesFirst(library, [follow?.first, suggested.language, session?.settings.defaults.language]).map(({ id, label }) => ({ label, run: () => sayMore({ language: id }) }))
    : [];
  const artworks = part === "artwork" && chosen?.printing ? artworksOf(library, chosen.printing.card_id) : [];
  const pictures = words.length === 0;
  const inPlace = pictures && !follow && choices.length === 0; // nothing to choose from: searching is the answer
  // What is most likely comes first, whatever the order of the catalog.
  const ordered = [...choices.filter(({ id }) => id === suggested.choice_id), ...choices.filter(({ id }) => id !== suggested.choice_id)];
  const likelyShown = ordered.filter(({ id }) => details.likely.includes(id)).length;
  const count = details.question === "rarity" ? ordered.length : likelyShown > 0 && details.question === "printing" ? likelyShown : details.question === "printing" ? UNREAD_FIRST : FIRST;
  const shown = all ? ordered : ordered.slice(0, count);
  const hidden = whole.length - shown.length;
  // The catalog often names no artwork for a printing; then it is the one the scanner saw, unless that is the question.
  const seenImage = details.open.includes("artwork") ? null : details.image_id;
  const hand = <ByHand details={details} language={language} onLanguage={(other) => setSaid({ ...said, language: other })} library={library} busy={answer.busy} onChoose={choose} onSend={(what, printing) => send(what, printing)} {...(inWindow && { onLook: setPointed })} />;
  const back = follow && !answer.busy ? () => {
    setFollow(undefined);
    answer.dismiss();
  } : undefined;
  // A key is a press on its button, so a wrong number stops both alike.
  const answersAt = useRef<HTMLDivElement>(null);
  const press = (index: number) => () => answersAt.current?.querySelectorAll<HTMLButtonElement>("[data-answer]")[index]?.click();
  const actions = !pictures ? words : artworks.length > 0 ? artworks : shown;
  // Enter takes only what the page itself puts first; without that there is nothing to accept.
  const first = shown[0];
  const preferred = !pictures ? words.findIndex((word) => word.best) : artworks.length === 0 && first && first.id === suggested.choice_id ? 0 : -1;
  useKeys(oneMore.busy ? {} : {
    Escape: inWindow ? undefined : back, // there it closes the window
    Enter: inPlace || answer.busy || preferred < 0 ? undefined : press(preferred),
    Delete: discarding ? undefined : () => onDiscard(members ?? [details]),
    ...Object.fromEntries(actions.slice(0, 9).map((_, index) => [`${index + 1}`, press(index)])),
  }, inWindow !== undefined);
  const printing = chosen?.printing;
  // The scanner could not read it, so a better picture helps more than any search. The question goes: the card comes once.
  const canRescan = !follow && !members && details.source === "camera" && (details.card_id === null || details.read_code !== null);
  const asksArtwork = details.card_id !== null && !members && (part === "artwork" || (!follow && details.question === "artwork"));

  const closeUp = part === "edition" ? "edition" : !part && details.question === "printing" ? "printing" : undefined;
  /** The answer under the mouse or with the focus is the one to compare with. */
  const pointing = (image: number | null) => (inWindow && image !== null ? { onPointerEnter: () => setPointed(image), onPointerLeave: () => setPointed(undefined), onFocus: () => setPointed(image), onBlur: () => setPointed(undefined) } : {});
  const Heading = inWindow ? "h3" : "h2"; // below the name of the window

  // The name of the card is the title of the window. What is certain beside it helps with a question about a word.
  const sure = !pictures && !asksCopy ? [printing?.code ?? printing?.set_code ?? details.set_code, printing?.rarity ?? details.rarity].filter(Boolean).join(", ") : "";
  const asked = (
    <div>
      <Heading className="review-asks" ref={heading} tabIndex={-1}>{follow ? FOLLOW[follow.part] : details.asks.text}</Heading>
      <p className="small">
        {inWindow ? sure && `${sure}.` : details.name ? `${details.name}${follow && printing ? `, ${printing.code ?? printing.set_code}, ${printing.rarity}` : ""}.` : follow && printing?.name ? `${printing.name}, ${printing.code ?? printing.set_code}, ${printing.rarity}.` : ""}
        {!follow && details.read_code && ` It reads ${details.read_code}, which the catalog does not have.`}
        {part === "edition" && details.looks_first && " It looks like a 1st Edition, but could not be read clearly."}
      </p>
    </div>
  );
  const why = follow?.why && <p className="field-error" role="status"><Icon name="warning" />{follow.why}</p>;
  const traits = !follow && <Traits details={details} said={said} likely={part === "edition" ? undefined : likely} likelyLanguage={suggested.complete && !together ? suggested.language : null} together={together} library={library} onSay={(next) => setSaid({ ...said, ...next })} {...(inWindow && { place: details.position ?? "" })} />;
  const equalCards = (
    <>
      {members && !follow && (
        <ul className="review-members" aria-label={`${members.length} cards`}>
          {members.map((one) => <li key={one.id}><Link to={`/review?card=${one.id}`} aria-label={`Only this one: ${one.name ?? "Card"}`} data-tip="Only this one"><MemberPicture address={one.card_url ?? one.frame_url} /></Link></li>)}
        </ul>
      )}
      {equal && !members && !follow && (pictures || together) && details.question !== "possible_copy" && (
        <CheckBox label={`The same answer for all ${equal.items.length} of this card`} checked={together} onChange={({ target }) => setTogether(target.checked)} />
      )}
    </>
  );
  // In the window a row has a small picture only, and the large one stands above them.
  const isLargeChoice = !inWindow || details.question === "artwork";
  const comparedWith = picturesOf(details, pictured, looked ?? null);
  const answers = (
    <>
      <PictureWindow title={details.name ?? "What it could be"} pictures={comparedWith} at={looked === undefined ? undefined : comparedWith.length - 1} onClose={() => setLooked(undefined)} />
      {inPlace ? <div className="review-words">{hand}</div> : pictures ? (
        <ul className={artworks.length > 0 || details.question === "artwork" ? "review-choices review-choices--large" : "review-choices"} aria-label="What it could be">
          {artworks.length > 0 ? artworks.map((image, index) => (
            <li key={image} {...pointing(image)}>
              <PictureButton name={`Artwork ${index + 1}`} onOpen={() => setLooked(image)}><CatalogPicture image={image} /></PictureButton><b>Artwork {index + 1}</b>
              <Button data-answer data-saves small busy={answer.busy} onClick={() => choose(chosen!.printing!, image)}>This one <span className="sr">Artwork {index + 1}</span>{index < 9 && <kbd>{index + 1}</kbd>}</Button>
            </li>
          )) : shown.map((one, index) => {
            const image = one.image_id ?? seenImage;
            const best = one.id === suggested.choice_id;
            const rarity = rarityOf(library, one.rarity);
            const name = inWindow && details.question !== "artwork" ? one.rarity : nameOf({ ...one, set_code: one.code }, choices.map((each) => ({ ...each, set_code: each.code })));
            return (
              <li key={one.id} className={one.id === printing?.id ? "review-chosen" : ""} {...pointing(image)}>
                {image === null ? <span className="review-none"><Icon name="cards" /></span> : isLargeChoice ? <PictureButton name={`${name}, ${one.code}`} onOpen={() => setLooked(image)}><CatalogPicture image={image} /></PictureButton> : <CatalogPicture image={image} />}
                <b>{name}</b>
                <span className="review-printing">{one.code} {rarity && <RarityStamp rarity={rarity} />}</span>
                {one.source === "region" && <small>Known from another language</small>}
                <Button data-answer data-saves {...(best && { look: "main" as const })} small busy={answer.busy && one.id === printing?.id} onClick={() => choose(one)}>{together && equal ? `All ${equal.items.length}` : "This one"} <span className="sr">{name}, {one.code}</span>{index < 9 && <kbd>{best ? "Enter" : index + 1}</kbd>}</Button>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="review-words">
          {words.map(({ label, best, discards, run }, index) => <Button key={label} data-answer data-saves={!discards || undefined} {...(best && { look: "main" as const })} busy={answer.busy || oneMore.busy} onClick={run}>{label} {index < 9 && <kbd>{best ? "Enter" : index + 1}</kbd>}</Button>)}
          {part === "edition" && forAll && <p className="small">Counts for all cards of this session. <Button small onClick={() => edition.setMixed(true)}>Only this card</Button></p>}
          {part === "edition" && edition.open && edition.mixed && <p className="small">Counts only for this card. <Button small onClick={() => edition.setMixed(false)}>All cards of this session</Button></p>}
        </div>
      )}
    </>
  );
  const notes = (
    <>
      {!(follow && neededBy(answer.problem?.error)) && <NotSavedNote change={answer} />}
      <NotSavedNote change={oneMore} />
    </>
  );
  const leave = (
    <>
      {/* Always there, so that "Discard" does not move when another card comes. */}
      <Button disabled={!onNext} onClick={onNext}>Next card{!inWindow && <> <kbd>↓</kbd></>}</Button>
      <Button look="danger" busy={discarding || oneMore.busy} onClick={() => onDiscard(members ?? [details])}>{members ? `Discard all ${members.length}` : "Discard"} <kbd>Del</kbd></Button>
    </>
  );
  const others = (
    <>
      {canRescan && <Button busy={discarding || oneMore.busy} onClick={() => onDiscard([details], true)}><Icon name="camera" />Scan it again</Button>}
      {asksArtwork && <MissingArtwork card={details.card_id!} printings={follow ? choices.filter(({ set_code: code, rarity }) => code === printing?.set_code && rarity === printing.rarity) : choices} busy={answer.busy} onAdded={(added) => choose(added)} />}
      {!follow && pictures && hidden > 0 && <Button look="quiet" onClick={() => setAll(true)}>All printings <small>{hidden + shown.length}</small></Button>}
      {!follow && !byHand && !inPlace && pictures && <Button look="quiet" onClick={() => setByHand(true)}>None of these</Button>}
    </>
  );

  if (inWindow) {
    const image = pointed ?? chosen?.what.image_id ?? printing?.image_id ?? details.image_id ?? first?.image_id ?? null;
    return (
      <>
        <CardPictures item={details} before={pictured} image={image}>{closeUp && <CloseUps details={details} part={closeUp} library={library} />}</CardPictures>
        {asked}
        {why}
        {equalCards}
        <div className="review-compare" ref={answersAt}>{answers}</div>
        {notes}
        <div className="review-others">
          {follow && <Button disabled={!back} onClick={back}>Back</Button>}
          {others}
        </div>
        {byHand && !follow && !inPlace && hand}
        {traits}
        <div className="actions review-leave">{inWindow.link}{leave}</div>
      </>
    );
  }
  return (
    <>
      {asked}
      {why}
      {traits}
      {equalCards}
      <div className="review-compare" ref={answersAt}>
        <OwnPicture details={details} before={pictured} image={chosen?.printing?.image_id ?? details.image_id ?? first?.image_id ?? null}>{closeUp && <CloseUps details={details} part={closeUp} library={library} />}</OwnPicture>
        {pictured && <Picture picture={picturesOf(details, pictured, null).find(({ name }) => name === otherName(details, pictured))} name={otherName(details, pictured)} />}
        {answers}
      </div>
      {notes}
      <div className="review-actions">
        {follow && <Button disabled={!back} onClick={back}>Back <kbd>Esc</kbd></Button>}
        {leave}
        {others}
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

/** `image`: the one of the catalog to compare with, large. */
export function OwnPicture({ details, before, image = details.image_id, children }: { details: Details; before?: Scanned | null | undefined; image?: number | null; children?: ReactNode }) {
  const [large, setLarge] = useState(false);
  const address = details.card_url ?? details.frame_url;
  const [failed, fail] = useFailedPictures();
  if (!address || failed.has(address)) return <div className="review-own"><span className="review-none"><Icon name="camera" /></span><span>No picture of this card</span></div>;
  return (
    <div className="review-own">
      <PictureButton name="Your card" onOpen={() => setLarge(true)}><img src={address} alt="Your card, as it was scanned" onError={() => fail(address)} /></PictureButton>
      <span>Your card</span>
      {children}
      <PictureWindow title={details.name ?? "Your card"} pictures={picturesOf(details, before, image)} at={large ? 0 : undefined} onClose={() => setLarge(false)} />
    </div>
  );
}

/** One of several equal cards, inside a link. */
function MemberPicture({ address }: { address: string | null }) {
  const [failed, fail] = useFailedPictures();
  return address && !failed.has(address) ? <img src={address} alt="" loading="lazy" onError={() => fail(address)} /> : <Icon name="camera" />;
}

function Picture({ picture, name }: { picture: LargeImage | undefined; name: string }) {
  const [large, setLarge] = useState(false);
  return (
    <div className="review-own">
      <ScannedPicture address={picture && (picture.small ?? picture.address)} name={name} alt={picture?.alt ?? ""} onOpen={() => setLarge(true)} icon="cards" />
      <span>{name}</span>
      {picture && <PictureWindow title={name} pictures={[picture]} at={large ? 0 : undefined} onClose={() => setLarge(false)} />}
    </div>
  );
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
        {details.frame_url && <Picture picture={{ name: "Camera picture", alt: "The camera picture", address: details.frame_url, otherShape: true }} name="Camera picture" />}
        {details.card_url && <Picture picture={{ name: "Straightened", alt: "Your card, straightened", address: details.card_url }} name="Straightened" />}
        {details.image_id !== null && <Picture picture={picturesOf(details, null, details.image_id).at(-1)} name="Catalog picture" />}
      </div>
    </div>
  );
}
