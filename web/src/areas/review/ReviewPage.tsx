import "./review.css";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { type RefObject, useDeferredValue, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useOpenLibrary } from "../../data/openLibrary";
import { cardsOf, itemsQuery, sessionQuery, useEditionForAll, useScanNews, useUndoHere } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Loading, LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { Row, Thumb } from "../../ui/Row";
import { SelectionBar } from "../../ui/SelectionBar";
import { useAddress } from "../../ui/useAddress";
import { useArrived } from "../../ui/useArrived";
import { useKeys } from "../../ui/useKeys";
import { VirtualList } from "../../ui/Virtual";
import { type Asked, ASKS, type Group, KINDS, nextOf, type Question } from "./answer";
import { AnswerSeveral } from "./AnswerSeveral";
import { detailsQuery, groupsQuery, isClear, type ListQuestion, printingsQuery, questionsQuery, useAcceptClear, useDeletePictures, useDiscard } from "./data";
import { FromProduct } from "./FromProduct";
import { useKeptOrder } from "./keptOrder";
import { type EditionForAll, OneQuestion, type OneQuestionProps } from "./OneQuestion";

const FEW = 8; // from here on a search is worth its place

export function Component() {
  useScanNews();
  const client = useQueryClient();
  const [params, setParams] = useAddress();
  const [text, setText] = useState("");
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());
  const [ticked, setTicked] = useState<ReadonlySet<string>>();
  const [several, setSeveral] = useState<readonly Question[]>();
  const [deleting, setDeleting] = useState(false);
  const [last, setLast] = useState<string>();
  const [hasSearch, setHasSearch] = useState<boolean>(); // decided anew after an answer, not while a question stands there
  const [mixedHere, setMixedHere] = useState<boolean>(); // at once, before the server says so

  const reason = params.get("show");
  const source = params.get("from");
  const question: ListQuestion = {
    state: params.has("skipped") ? "skipped" : "pending",
    reason: reason && Object.hasOwn(KINDS, reason) ? (reason as Asked) : undefined,
    source: source === "scan" || source === "import" ? source : undefined,
    text: useDeferredValue(text.trim()),
  };
  const list = useQuery({ ...questionsQuery(question), placeholderData: keepPreviousData });
  const session = useQuery(sessionQuery);
  const { data: groups, isPending: noGroups } = useQuery(groupsQuery);
  const { library, error: noLibrary } = useOpenLibrary();
  const arrived = useArrived(list.isPending, noGroups, library === undefined && !noLibrary);
  const navigate = useNavigate();
  const put = (changes: Record<string, string | undefined>, flushSync = false) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    return next;
  }, { replace: true, preventScrollReset: true, flushSync });

  // An answered card leaves the list at once; the list from the server follows.
  const waiting = (list.data?.items ?? []).filter(({ id, revision }) => !answered.has(`${id} ${revision}`));
  const which = list.isPlaceholderData || !list.data ? undefined : JSON.stringify(question);
  const every = useKeptOrder(waiting, which);
  const equal = groupsOf(every, groups);
  const inGroups = params.has("groups") && question.state === "pending" && equal.size > 0;
  const firsts = useKeptOrder([...equal.values()].map((group) => group[0]!), which);
  const items = inGroups ? firsts : every;
  const ids = items.map(({ id }) => id);
  const wanted = params.get("card");
  // The question that is shown stays, also if another card comes before it.
  const current = items.find(({ id }) => id === wanted) ?? items.find(({ id }) => id === last) ?? items[0];
  if (current && current.id !== last) setLast(current.id);
  const next = current && nextOf(ids, current.id);
  useEffect(() => {
    if (next) void client.prefetchQuery(detailsQuery(next));
  }, [client, next]);

  const total = Object.values(list.data?.by_question ?? {}).reduce((sum, count) => sum + count, 0);
  if (list.data && arrived && current && hasSearch === undefined) setHasSearch(total >= FEW);
  const leave = (gone: readonly string[]) => {
    setHasSearch(undefined);
    const left = new Set(gone);
    setAnswered((old) => new Set([...old, ...every.filter(({ id }) => left.has(id)).map(({ id, revision }) => `${id} ${revision}`)]));
    if (current && left.has(current.id)) {
      const at = ids.indexOf(current.id);
      put({ card: ids.slice(at + 1).find((id) => !left.has(id)) ?? ids.slice(0, at).findLast((id) => !left.has(id)) });
    }
  };
  const scanAgain = useRef(false);
  const discard = useDiscard((gone) => {
    leave(gone);
    setTicked((old) => old && new Set());
    if (scanAgain.current) void navigate("/scan");
  });
  const editionForAll = useEditionForAll();
  const accept = useAcceptClear();
  const deletePictures = useDeletePictures();
  const { undo, tip } = useUndoHere(session.data, "review", () => setAnswered(new Set())); // it may come back as it was
  const same = session.data?.settings.same_for_all;
  const mixed = mixedHere ?? same?.mixed_editions ?? false;
  const setMixed = (on: boolean) => {
    setMixedHere(on);
    editionForAll.run(on ? "mixed" : "ask");
  };
  const lookAtLatest = async () => {
    const newest = (await client.fetchQuery(itemsQuery).catch(() => [])).findLast(({ state, skipped: later, frame_url: picture }) => state === "needs_review" && !later && picture);
    if (!newest) return void say("No scanned card waits.");
    setText("");
    put({ show: undefined, from: undefined, skipped: undefined, card: newest.id });
  };
  const move = (by: number) => {
    const to = current && ids[ids.indexOf(current.id) + by];
    if (to) put({ card: to }, true); // at once: the next key already belongs to that card
  };
  useKeys({ z: undo, j: () => move(1), k: () => move(-1), ArrowDown: () => move(1), ArrowUp: () => move(-1) });

  if (!list.data || !arrived) {
    return (
      <Page title="Review">
        {list.error ? (
          <Empty icon="warning" title="The questions could not be loaded" action={<Button look="main" onClick={() => void list.refetch()}>Try again</Button>}>Nothing is lost. {messageOf(list.error)}</Empty>
        ) : <LoadingRows label="Loading the questions" />}
      </Page>
    );
  }

  const { by_question: kinds, by_source: sources, pending, skipped } = list.data;
  const clear = every.filter(isClear);
  const chosen = every.filter(({ id }) => ticked?.has(id));
  const isFiltered = question.reason !== undefined || question.source !== undefined || question.text !== "";
  const showAll = () => {
    setText("");
    put({ show: undefined, from: undefined });
  };
  const nothingAtAll = pending === 0 && skipped === 0 && !isFiltered;
  const ready = session.data?.counts.ready ?? 0;
  return (
    <Page
      title="Review" bare
      intro={question.state === "skipped" ? `${cardsOf(skipped)} skipped. They are not saved until you answer.` : pending > 0 && `${cardsOf(pending)} ${pending === 1 ? "needs" : "need"} a decision.`}
      actions={
        <div className="review-top">
          <Button look="quiet" disabled={!undo} onClick={undo} data-tip={tip}><Icon name="undo" />Undo <kbd>Z</kbd></Button>
          {items.length > 0 && !inGroups && <Button disabled={items.length === 1 && !ticked} aria-pressed={ticked !== undefined} onClick={() => setTicked(ticked ? undefined : new Set())}>{ticked ? "Done" : "Select several"}</Button>}
          <MenuButton
            label="Review" entries={[
              { label: "Latest scan", icon: "camera", onSelect: () => void lookAtLatest() },
              { label: `Accept ${cardsOf(clear.length)}`, hint: "Nothing about them is open", icon: "check", disabled: clear.length === 0, onSelect: () => accept.run(clear) },
              { label: "Delete camera pictures", hint: "Of answered cards, for good", icon: "trash", danger: true, onSelect: () => setDeleting(true) },
            ]}
          />
        </div>
      }
    >
      <div className="review-notes">
        <NotSavedNote change={accept} />
        <NotSavedNote change={editionForAll} />
        <NotSavedNote change={discard} />
        <NotSavedNote change={deletePictures} />
      </div>
      {!nothingAtAll && (
        <div className="review-bar">
          <Chips label="Questions">
            <Chip on={!isFiltered && !inGroups && question.state === "pending"} onChange={() => { showAll(); put({ show: undefined, from: undefined, skipped: undefined, groups: undefined }); }}>{`All ${question.state === "pending" && !question.text ? total : pending}`}</Chip>
            {(Object.keys(KINDS) as Asked[]).filter((kind) => kinds[kind] || question.reason === kind).map((kind) => (
              <Chip key={kind} on={question.reason === kind} onChange={(on) => put({ show: on ? kind : undefined })}>{`${KINDS[kind]} ${kinds[kind] ?? 0}`}</Chip>
            ))}
            {(equal.size > 0 || inGroups) && question.state === "pending" && <Chip on={inGroups} icon="copies" onChange={(on) => { setTicked(undefined); put({ groups: on ? "1" : undefined, card: undefined }); }}>{`Equal cards ${equal.size}`}</Chip>}
            {(sources["import"] || question.source) && <Chip on={question.source === "import"} onChange={(on) => put({ from: on ? "import" : undefined })}>{`From an import ${sources["import"] ?? 0}`}</Chip>}
            {(skipped > 0 || question.state === "skipped") && <Chip on={question.state === "skipped"} onChange={(on) => put({ skipped: on ? "1" : undefined })}>{`Skipped ${skipped}`}</Chip>}
          </Chips>
          {(hasSearch || text) && <SearchInput label="Search" value={text} onChange={setText} />}
        </div>
      )}
      {!current ? (
        isFiltered ? <Empty icon="search" title="No question matches" action={<Button onClick={showAll}>Clear filters</Button>} />
          : question.state === "skipped" || skipped > 0 ? (
            <Empty icon="check" title={question.state === "skipped" ? "No card is skipped" : "Only skipped cards are left"} action={<Button look="main" onClick={() => put({ skipped: question.state === "skipped" ? undefined : "1" })}>{question.state === "skipped" ? "Back to the questions" : `Answer ${cardsOf(skipped)}`}</Button>} />
          ) : (
            <Empty icon="check" title="Nothing to review" action={ready > 0 ? <ButtonLink look="main" to="/scan/session">Look at {cardsOf(ready)} and save</ButtonLink> : <ButtonLink look="main" to="/scan"><Icon name="camera" />Scan more</ButtonLink>} />
          )
      ) : (
        <div className={ticked ? "review review--selecting" : "review"}>
          <section className="review-list" aria-labelledby="review-waiting">
            <h2 id="review-waiting" data-tip="Arrow keys: next and last">{question.state === "skipped" ? "Skipped" : "Waiting"}</h2>
            {ticked && <Button look="quiet" small onClick={() => setTicked(new Set(ids))}>Select all {items.length}</Button>}
            <VirtualList
              id="review" label="Waiting cards" count={items.length}
              render={(index) => {
                const item = items[index]!;
                const name = item.name ?? "Unknown card";
                const count = inGroups ? equal.get(item.id)!.length : 1;
                return (
                  <Row
                    key={item.id} before={<Thumb picture={item.image_id === null ? undefined : cardPicture(item.image_id)} />}
                    title={<span className={item.id === current.id ? "review-here" : ""} aria-current={item.id === current.id || undefined}>{name}{count > 1 && ` ×${count}`}</span>}
                    detail={ASKS[item.asks.field]}
                    onOpen={() => {
                      put({ card: item.id });
                      document.querySelector("#content .review-one")?.scrollIntoView({ block: "nearest" });
                    }}
                    select={ticked && {
                      name, checked: ticked.has(item.id),
                      onChange: (on) => setTicked(new Set(on ? [...ticked, item.id] : [...ticked].filter((id) => id !== item.id))),
                    }}
                  />
                );
              }}
            />
          </section>
          <QuestionPlace
            key={`${current.id} ${inGroups}`} id={current.id} question={current} members={inGroups ? equal.get(current.id) : undefined}
            isAnswered={({ id, revision }) => answered.has(`${id} ${revision}`)}
            edition={{ open: same?.first_edition === null, mixed, setMixed }}
            onDone={leave}
            onDiscard={(gone, again) => {
              scanAgain.current = again === true;
              discard.run(gone);
            }}
            discarding={discard.busy}
          />
        </div>
      )}
      <SelectionBar count={chosen.length} onClear={() => setTicked(new Set())}>
        <Button onClick={() => setSeveral(chosen)}>Answer together</Button>
        <Button look="danger" busy={discard.busy} onClick={() => discard.run(chosen)}>Discard</Button>
      </SelectionBar>
      <AnswerSeveral
        items={several} onClose={() => setSeveral(undefined)}
        onDone={(gone) => {
          leave(gone);
          setTicked(new Set());
        }}
      />
      <Dialog
        open={deleting} onClose={() => setDeleting(false)} title="Delete the camera pictures?"
        actions={<><Button onClick={() => setDeleting(false)}>Cancel</Button><Button look="confirm" onClick={() => { setDeleting(false); deletePictures.run("answered"); }}>Delete pictures</Button></>}
      >
        <p>Those of answered cards, for good. The cards stay, and so do the pictures of open questions.</p>
      </Dialog>
    </Page>
  );
}

/** Cards with the same question, by the id of the first. A single one is no group, and from which product a card is, is asked for each. */
function groupsOf(items: readonly Question[], groups: readonly Group[] | undefined): Map<string, Question[]> {
  const equal = (groups ?? []).filter(({ question }) => question !== "product").map((group) => {
    const ids = new Set(group.items.map(({ id }) => id));
    return items.filter(({ id }) => ids.has(id));
  }).filter(({ length }) => length > 1);
  return new Map(equal.map((group) => [group[0]!.id, group]));
}

interface PlaceProps {
  id: string;
  question: Question;
  members: readonly Question[] | undefined;
  isAnswered: OneQuestionProps["isAnswered"];
  edition: EditionForAll;
  onDone: (ids: string[]) => void;
  onDiscard: (items: readonly Question[], again?: boolean) => void;
  discarding: boolean;
}

/** On a phone the button that answered the last one stands further down than the next question. Not hidden behind the bar at the top either. */
function ComeIntoView({ place }: { place: RefObject<HTMLElement | null> }) {
  useEffect(() => {
    const element = place.current;
    if (element && element.getBoundingClientRect().top < parseFloat(getComputedStyle(element).scrollMarginTop)) element.scrollIntoView({ block: "start" });
  }, [place]);
  return null;
}

/** The question itself, with what the list knows about it until its choices are there. */
function QuestionPlace({ id, question, ...rest }: PlaceProps) {
  const details = useQuery(detailsQuery(id));
  const card = details.data?.card_id ?? null;
  // The other printings add a button beside "None of these"; so the question comes with them.
  const printings = useQuery({ ...printingsQuery(card ?? 0), enabled: card !== null });
  const arrived = useArrived(details.isPending, printings.isLoading);
  const place = useRef<HTMLElement>(null);
  const shown = arrived ? details.data : undefined;
  // To discard a card nobody has to wait for its choices.
  useKeys({ Delete: shown || rest.discarding ? undefined : () => rest.onDiscard(rest.members ?? [question]) });
  // From before the card changed, e.g. was skipped: an answer to that would be refused. The new ones are on their way.
  // The question stays where it is, with what was entered and with the word that an answer was not saved.
  const isOld = shown !== undefined && shown.revision < question.revision && details.isFetching;
  return (
    <section ref={place} className="review-one" data-decision inert={isOld} aria-label={question.asks.text}>
      {/* Once more when the choices are there: the page grows then. */}
      <ComeIntoView key={String(shown !== undefined)} place={place} />
      {shown?.question === "product" ? <FromProduct details={shown} {...rest} /> : shown ? <OneQuestion details={shown} {...rest} /> : (
        <>
          <h2 className="review-asks">{question.asks.text}</h2>
          {details.error ? <Empty icon="warning" title="This question could not be loaded" action={<Button onClick={() => void details.refetch()}>Try again</Button>}>{messageOf(details.error)}</Empty> : <Loading lines={6} label="Loading the choices" />}
        </>
      )}
    </section>
  );
}
