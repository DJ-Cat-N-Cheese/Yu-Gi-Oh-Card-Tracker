import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";
import { useChoice } from "../../data/choice";
import type { Library } from "../../data/library";
import { cardsOf, type Item, itemsQuery, mine, sayStep, sessionQuery, useStep, takeBack } from "../../data/scan";
import { newKey } from "../../data/tries";
import { codeOnCard, knownCodes, onCard } from "../../data/setCodes";
import { Button, ButtonLink } from "../../ui/Button";
import { Artworks } from "../../ui/Artworks";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, SetCodeField } from "../../ui/Field";
import { Chip, Chips } from "../../ui/Chip";
import { Icon } from "../../ui/Icon";
import { LanguageStays } from "../../ui/LanguageStays";
import { Loading } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PictureButton, PictureHost, useShowPicture } from "../../ui/PictureWindow";
import { picturesOf } from "../../ui/question/pictures";
import { ScannedPicture } from "../../ui/question/ScannedPicture";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useKeys } from "../../ui/useKeys";
import { useWithoutLetters } from "../../ui/useWithoutLetters";
import { useSetCode } from "../../ui/useReadField";
import { printingsQuery, seen, useItemsChange } from "./data";
import { isByScanner, isReadLater } from "./late";
import { PositionFields, usePosition } from "./PositionFields";
import { CatalogPicture } from "../../ui/CatalogPicture";

type Schemas = components["schemas"];
type Condition = Schemas["ScanItemsBatch"]["condition"];

/** The questions of Review, loaded with the first card that has one. */
const { useLater: useQuestions } = loadLater(() => import("../../ui/question/QuestionInWindow"));

/** The card that the window shows now. */
interface Shown {
  /** The one it was opened for; another one starts anew. */
  from: Item;
  id: string;
  /** Its question was shown here. */
  asked: boolean;
  /** And answered here. */
  answered: boolean;
  /** The step of that answer. */
  step?: string | null | undefined;
  /** That answer was taken back here. The card can be clear all the same, from a later reading. */
  undone?: boolean | undefined;
  /** For whom the answer counted, if not only for this card. */
  forWhom?: string | undefined;
  /** As it is on the screen. A later reading of the scanner does not change it under the hand. */
  held?: Item | undefined;
  /** Goes up when the later reading is asked for: then the window starts anew with it. */
  turn: number;
}

/**
 * What is to be changed: one card, or several at once. A card with an open question is asked about first, here as in
 * Review; then come its fields, and the next open card without closing the window.
 */
export function ChangeDialog({ items, library, onClose, onDone }: { items: readonly Item[] | undefined; library: Library | undefined; onClose: () => void; onDone?: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  const first = items?.length === 1 ? items[0] : undefined;
  const [last, setLast] = useState<Shown>();
  const now: Shown | undefined = first && (last?.from === first ? last : { from: first, id: first.id, asked: false, answered: false, turn: 0 });
  const { data: all } = useQuery({ ...itemsQuery, enabled: first !== undefined });
  const listed = all?.find(({ id }) => id === now?.id);
  const newest = listed ?? (now?.id === first?.id && !now?.asked ? first : undefined); // a question about a card that is gone has no answer
  const isLate = now?.held !== undefined && newest !== undefined && isReadLater(now.held, newest);
  const only = isLate ? now.held : newest;
  const asks = only?.state === "needs_review";
  const questions = useQuestions(asks);
  if (now && ((asks && !now.asked) || only !== now.held)) setLast({ ...now, asked: now.asked || asks, held: only });
  const waiting = (all ?? []).filter(({ id, state }) => state === "needs_review" && id !== now?.id);
  // In the order of scanning, then from the start.
  const next = waiting.find(({ order }) => order > (only?.order ?? 0)) ?? waiting[0];

  const goOn = useRef(false);
  const nextButton = useRef<HTMLButtonElement>(null);
  const close = () => {
    setBusy(false);
    setLast(undefined);
    onClose();
  };
  const goToNext = () => {
    setBusy(false);
    if (now && next) setLast({ from: now.from, id: next.id, asked: true, answered: false, turn: 0 });
    else close();
  };
  const done = () => {
    if (goOn.current) return goToNext();
    onDone?.();
    close();
  };
  const navigate = useNavigate();
  const here = useLocation().pathname;
  const isAnswered = now?.answered === true && !asks;
  useEffect(() => {
    if (isAnswered) nextButton.current?.focus({ preventScroll: true }); // the button that answered is gone
  }, [isAnswered]);

  const props = { id: form, library, onBusy: setBusy, onDone: done };
  const submit = { type: "submit", form, busy } as const;
  const actions = asks && !questions.failed ? undefined : now?.asked ? (
    <>
      <Button {...submit} {...(!next && { look: "main", ref: nextButton, "aria-describedby": `${form}-said` })} onClick={() => { goOn.current = false; }}>Done</Button>
      {next && <Button {...submit} ref={nextButton} aria-describedby={`${form}-said`} look="main" onClick={() => { goOn.current = true; }}>Next open card ({waiting.length})</Button>}
    </>
  ) : <><Button onClick={close}>Cancel</Button><Button {...submit} look="main" onClick={() => { goOn.current = false; }}>Change</Button></>;
  return (
    <Dialog open={items !== undefined} onClose={close} title={first ? (only?.name ?? "Unknown card") : `Change ${cardsOf(items?.length ?? 0)}`} actions={actions}>
      {!first ? items && <SeveralForm {...props} items={items} /> : (
        <PictureHost><div className={now?.asked ? "scan-one scan-one--asked dialog-question" : "scan-one"}>
          <FromTheTop key={`${now?.id} ${asks} ${now?.turn}`} />
          {!only ? <form id={form} onSubmit={(event) => { event.preventDefault(); done(); }}><p>This card is not in the list any more.</p></form> : !asks || questions.failed ? (
            <OneForm key={`${only.id} ${now?.turn}`} {...props} item={only}>{now?.asked && !asks && !now.undone && <Answered id={`${form}-said`} item={only} here={now.answered} step={now.step} forWhom={now.forWhom} onUndone={() => setLast({ ...now, answered: false, undone: true })} />}</OneForm>
          ) : questions.module ? (
            <questions.module.QuestionInWindow
              key={`${only.id} ${now?.turn}`} item={only} library={library} isOpen={(id) => id === only.id || waiting.some((one) => one.id === id)}
              onAnswered={(given, step) => setLast({ ...now!, answered: true, step, undone: false, forWhom: given?.forAll ? "for all cards of this session" : given && given.items.length > 1 ? `for ${cardsOf(given.items.length)}` : undefined })} onNext={next && goToNext}
              onDiscarded={(again) => {
                if (!again) return goToNext();
                close();
                if (here !== "/scan") void navigate("/scan");
              }}
            />
          ) : <div className="scan-form"><Compare item={only} artwork={only.image_id} /><Loading lines={5} label="Loading the question" /></div>}
          <div className="scan-late" role="status">
            {isLate && <p>There is a better reading <Button small onClick={() => setLast({ ...now, held: newest, turn: now.turn + 1 })}>Show it</Button></p>}
          </div>
        </div></PictureHost>
      )}
    </Dialog>
  );
}

/** Another card or its fields: the window starts with the pictures again. */
function FromTheTop() {
  const place = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    place.current?.closest(".dialog")?.scrollTo(0, 0); // new browsers return a promise, which must not become the clean-up
  }, []);
  return <span ref={place} hidden />;
}

/** What the card is now that its question is answered, and the way back to the question. */
function Answered({ id, item, here, step, forWhom, onUndone }: { id: string; item: Item; here: boolean; step: string | null | undefined; forWhom: string | undefined; onUndone: () => void }) {
  const client = useQueryClient();
  const [key] = useState(newKey); // the same for every press, so that it is done once
  // The step of the answer given here, not the last one: the camera or another device may have done something since.
  const undo = step ? async () => {
    if (await takeBack(client, step, "Undone", key)) onUndone();
  } : undefined;
  useKeys({ z: here ? undo : undefined }, true);
  const what = [item.set_code, item.rarity, item.first_edition !== null && (item.first_edition ? "1st Edition" : "Unlimited"), item.product?.name].filter(Boolean).join(", ");
  return (
    <p className="scan-answered" id={id}>
      <Icon name="check" /><span>{here ? "Answered" : isByScanner(item) ? "Read once more" : "Answered meanwhile"}{here && forWhom && ` ${forWhom}`}{what && `: ${what}`}</span>
      {here && undo && <Button look="quiet" small onClick={() => void undo()}><Icon name="undo" />Undo <kbd>Z</kbd></Button>}
    </p>
  );
}

interface FormProps {
  id: string;
  library: Library | undefined;
  onBusy: (busy: boolean) => void;
  onDone: () => void;
}

const Languages = ({ library }: { library: Library | undefined }) => library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Conditions = ({ library }: { library: Library | undefined }) => library?.vocabulary.conditions.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Storages = ({ library }: { library: Library | undefined }) => library?.storages.map(({ name }) => <option key={name} value={name}>{name}</option>);

const OTHER = "other";
const NONE: readonly string[] = [];

/** Works with the card as it was when the form came: a change from elsewhere meanwhile is not overwritten. */
function OneForm({ item: now, children, ...rest }: FormProps & { item: Item; children?: ReactNode }) {
  const [item] = useState(now);
  return <Fields {...rest} item={item}>{children}</Fields>;
}

function Fields({ id, item, library, onBusy, onDone, children }: FormProps & { item: Item; children: ReactNode }) {
  const client = useQueryClient();
  const clear = item.state === "ready" || item.filed; // otherwise what it is belongs to its question in Review
  const { data: listed = [] } = useQuery({ ...printingsQuery(item.card_id ?? 0), enabled: clear && item.card_id !== null });
  const [language, setLanguage] = useState(item.language ?? "");
  const regions = library?.vocabulary.regions ?? {};
  // The catalog names most printings in English. The card keeps its language, so the codes are shown as they are on it.
  const printings = onCard(listed, language, regions);
  const now = onCard(listed, item.language, regions).find((one) => one.code === item.set_code && one.rarity === item.rarity && (one.image_id === null || one.image_id === item.image_id));
  /** The same printing in the chosen language; it may be another row of the catalog there. */
  const inLanguage = (wanted: string | undefined) => {
    const row = listed.find((one) => one.id === wanted);
    return row && (printings.find((one) => one.id === wanted) ?? printings.find((one) => one.code === codeOnCard(row.set_code, language, regions) && one.rarity === row.rarity && one.image_id === row.image_id));
  };
  const current = inLanguage(now?.id);
  const [picked, setPicked] = useState<string>();
  const [artwork, setArtwork] = useState(item.image_id);
  const chosen = inLanguage(picked) ?? current;
  const isOther = picked === OTHER;
  const known = useMemo(() => knownCodes(library?.printings.code ?? NONE, library?.vocabulary.regions ?? {}), [library]);
  const code = useSetCode({ known, mayLack: true, start: item.set_code ?? "" });
  const without = useWithoutLetters(code.value, language, listed, library);
  const rarity = useField(item.rarity ?? "", (text) => (text ? undefined : "Choose the rarity"));
  const [lacks, setLacks] = useState(false);
  const [edition, setEdition] = useState(item.first_edition ? "first" : "unlimited");
  const [condition, setCondition] = useState(item.condition);
  const [storage, setStorage] = useState(item.storage ?? "");
  const position = usePosition(item.position, storage === (item.storage ?? ""), library?.storages.find(({ name }) => name === storage)?.type);
  const [more, setMore] = useState(0);
  const change = useStep({
    send: (body: Schemas["ScanItemChange"], once) => take(api.PATCH("/api/v1/scan/items/{item_id}", { params: { path: { item_id: item.id } }, body, headers: mine(once) })),
    refreshes: ["scan", "review"],
    onSaved: (saved) => {
      sayStep(client, more > 0 ? `${more} more ${item.name ?? "copies"}` : `${item.name ?? "Card"} changed`, saved?.undo_id);
      onBusy(false);
      onDone();
    },
    onNotSaved: () => onBusy(false),
  });
  // Only when the server says so: nobody has to know beforehand what the catalog has.
  const unknown = change.problem?.error instanceof ApiError && change.problem.error.code === "printing_unknown";
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [...(isOther ? [code, rarity] : []), ...position.fields])) return;
    const body: Schemas["ScanItemChange"] = {
      revision: item.revision, more_copies: more, not_in_catalog: isOther && (lacks || (without.on && !item.filed)),
      ...(condition !== item.condition && { condition: condition as Condition }),
      ...(storage !== (item.storage ?? "") && { storage: storage || null }),
      ...(position.value !== item.position && { position: position.value }),
      ...(clear && language !== item.language && { language }),
      ...(clear && (edition === "first") !== item.first_edition && { first_edition: edition === "first" }),
      ...(isOther && code.value !== null && { set_code: lacks ? without.meant! : code.value, rarity: rarity.value, ...(artwork !== null && { image_id: artwork }) }),
      ...(clear && !isOther && chosen && (chosen !== current || artwork !== item.image_id || language !== item.language) && {
        printing_id: chosen.id, ...(chosen.image_id === null && artwork !== null && { image_id: artwork }),
      }),
    };
    if (Object.keys(body).length === 3 && more === 0) return onDone();
    onBusy(true);
    change.run(body);
  };
  // Where the catalog names no artwork for a printing, the card may show any of them.
  const at = item.card_id === null ? undefined : library?.cardOf.get(item.card_id);
  const images = ((at === undefined ? undefined : library?.cards.images[at]) ?? []).filter((image) => printings.some(({ image_id: own }) => own === null || own === image));
  const options = printings.filter(({ image_id: own }) => own === null || artwork === null || own === artwork);
  const show = (image: number) => {
    setArtwork(image);
    if (isOther) return;
    const fits = printings.filter(({ image_id: own }) => own === null || own === image);
    const same = fits.find((one) => one.code === chosen?.code && one.rarity === chosen.rarity);
    setPicked((same ?? fits[0])?.id);
  };
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <Compare item={item} artwork={artwork} />
      {children}
      {clear ? (
        <>
          <Artworks images={images} value={artwork} onChange={show} />
          <Select label="Printing" value={isOther ? OTHER : (chosen?.id ?? "")} onChange={({ target }) => setPicked(target.value)}>
            {!chosen && <option value="">{[item.set_code, item.rarity].filter(Boolean).join(", ")}</option>}
            {options.map((one) => <option key={one.id} value={one.id}>{[one.code, one.rarity].filter(Boolean).join(", ")}</option>)}
            {item.card_id !== null && <option value={OTHER}>Another set code or rarity</option>}
          </Select>
          {isOther && (
            <div className="scan-pair">
              <SetCodeField label="Set code" {...code.props} />
              <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={({ target }) => rarity.set(target.value)}>
                <option value="" disabled>Choose</option>
                {rarity.value && !library?.rarities.some(({ label }) => label === rarity.value) && <option value={rarity.value}>{rarity.value}</option>}
                {library?.rarities.filter((one) => one.known).map(({ label }) => <option key={label} value={label}>{label}</option>)}
              </Select>
            </div>
          )}
          {isOther && <LanguageStays code={without} library={library} onChange={setLanguage} mayLack={!item.filed} />}
          {isOther && !item.filed && (unknown || lacks) && <CheckBox label="It exists, add it to the catalog" checked={lacks} onChange={({ target }) => setLacks(target.checked)} />}
          <div className="scan-pair">
            <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}><Languages library={library} /></Select>
            <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
              <option value="unlimited">Unlimited</option>
              <option value="first">1st Edition</option>
            </Select>
          </div>
        </>
      ) : item.state === "needs_review" && <ButtonLink to={`/review?card=${item.id}`}>Answer in Review</ButtonLink>}
      <div className="scan-pair">
        <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}><Conditions library={library} /></Select>
        {!item.filed && <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}><option value="">No storage</option>{item.storage && library && !library.storages.some(({ name }) => name === item.storage) && <option value={item.storage}>{item.storage}, not in this collection</option>}<Storages library={library} /></Select>}
      </div>
      {!item.filed && <PositionFields position={position} />}
      {clear && !item.filed && <div className="scan-more"><span>More copies of it</span><Stepper label="More copies of it" min={0} max={99} value={more} onChange={setMore} /></div>}
      <NotSavedNote change={change} />
    </form>
  );
}

/** The card that was scanned beside the one of the catalog: a look tells whether they are the same. */
function Compare({ item, artwork }: { item: Item; artwork: number | null }) {
  const own = item.card_url ?? item.frame_url;
  const show = useShowPicture(item.name ?? "Your card", picturesOf(item, null, artwork));
  return (
    <div className="scan-compare">
      <figure>
        <ScannedPicture address={own} name="Your card" alt="Your card, as it was scanned" onOpen={show("Your card")} none="scan-no-picture" />
        <figcaption>Your card</figcaption>
      </figure>
      <figure>
        {artwork === null ? <span className="scan-no-picture"><Icon name="cards" /></span> : <PictureButton name="Catalog picture" onOpen={show("Catalog")}><CatalogPicture image={artwork} alt="The card in the catalog" /></PictureButton>}
        <figcaption>Catalog</figcaption>
      </figure>
    </div>
  );
}

const KEEP = "keep";
const PARTS = ["language", "condition", "storage"] as const;
const PART_WORDS = { language: "Language", condition: "Condition", storage: "Storage" } as const;

function SeveralForm({ id, items, library, onBusy, onDone }: FormProps & { items: readonly Item[] }) {
  // What these cards take from "New cards", the same as last time; every field can still say something else.
  const { data: session } = useQuery(sessionQuery);
  const { defaults, same_for_all: same } = session?.settings ?? {};
  const now = { language: same?.language ?? defaults?.language ?? KEEP, condition: defaults?.condition ?? KEEP, storage: defaults ? (defaults.storage ?? "") : KEEP };
  const [taken, setTaken] = useChoice("scan.update", [], PARTS);
  const [typed, setTyped] = useState<Partial<Record<(typeof PARTS)[number], string | undefined>>>({});
  const valueOf = (part: (typeof PARTS)[number]) => typed[part] ?? (taken.includes(part) ? now[part] : KEEP);
  const setPart = (part: (typeof PARTS)[number], value: string) => setTyped({ ...typed, [part]: value });
  const [edition, setEdition] = useState(KEEP);
  const open = items.filter(({ state }) => state !== "ready").length;
  const condition = valueOf("condition");
  const storage = valueOf("storage");
  const language = open === 0 ? valueOf("language") : KEEP;
  const change = useItemsChange(onDone, () => onBusy(false));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const what = {
      ...(condition !== KEEP && { condition: condition as Condition }),
      ...(storage !== KEEP && { storage: storage || null }),
      ...(language !== KEEP && { language }),
      ...(edition !== KEEP && { first_edition: edition === "first" }),
    };
    if (Object.keys(what).length === 0) return onDone();
    onBusy(true);
    change.run({ action: "change", items: seen(items), ...what });
  };
  const keep = <option value={KEEP}>Leave as it is</option>;
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <div className="scan-part">
        <span>As for new cards</span>
        <Chips label="As for new cards">
          {PARTS.filter((part) => part !== "language" || open === 0).map((part) => (
            <Chip
              key={part} on={taken.includes(part)}
              onChange={(on) => {
                setTyped({ ...typed, [part]: undefined });
                setTaken(on ? [...taken, part] : taken.filter((one) => one !== part));
              }}
            >
              {PART_WORDS[part]}
            </Chip>
          ))}
        </Chips>
      </div>
      <Select label="Condition" value={condition} onChange={({ target }) => setPart("condition", target.value)}>{keep}<Conditions library={library} /></Select>
      <Select label="Storage" value={storage} onChange={({ target }) => setPart("storage", target.value)}>{keep}<option value="">No storage</option><Storages library={library} /></Select>
      {open === 0 ? (
        <>
          <Select label="Language" value={language} onChange={({ target }) => setPart("language", target.value)}>{keep}<Languages library={library} /></Select>
          <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
            {keep}
            <option value="unlimited">Unlimited</option>
            <option value="first">1st Edition</option>
          </Select>
        </>
      ) : <p className="small">{cardsOf(open)} still have an open question. Language and edition can be changed after that.</p>}
      <NotSavedNote change={change} />
    </form>
  );
}
