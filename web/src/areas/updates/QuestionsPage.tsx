import "./updates.css";

import { useQuery } from "@tanstack/react-query";
import { type MouseEvent, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { useUndoEntry } from "../../data/lastUndo";
import { overviewQuery } from "../../data/rowPicture";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LargePicture } from "../../ui/LargePicture";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { NowAfter } from "../../ui/NowAfter";
import { Empty, Page } from "../../ui/Page";
import { List, Row, Thumb } from "../../ui/Row";
import { useArrived } from "../../ui/useArrived";
import { questionsQuery, repairQuery } from "./data";
import { type Answers, type Choice, type Group, groupQuestions, type Question, scanOf, someText, withImages, withPictures } from "./questions";
import { useAnswers } from "./useAnswers";

const FIRST = 8;
const MORE = 30;

type OnAnswer = (answers: Answers, label: string, name?: string) => void;

/** What the sources do not agree on. Nothing is changed before somebody has answered. */
export function Component() {
  const updates = useQuery(questionsQuery);
  const repairs = useQuery(repairQuery);
  const arrived = useArrived(useQuery(overviewQuery).isPending); // "Your card" stands before the answers
  const { change, answer, hidden } = useAnswers();
  const undo = useUndoEntry();
  // What comes while somebody answers waits behind a button: a new row would push the others away under the finger.
  const [known, setKnown] = useState<ReadonlySet<string>>(new Set());
  const { groups, fresh } = useMemo(() => {
    if (!updates.data || !repairs.data) return { fresh: [] };
    const open = [...updates.data, ...repairs.data.groups.flatMap(({ entries }) => entries)].map(({ id }) => id).filter((id) => !hidden.has(id));
    const shown = new Set(open.filter((id) => known.has(id)));
    const faults = repairs.data.groups.map((group) => ({ ...group, entries: group.entries.filter(({ id }) => shown.has(id)) })).filter(({ entries }) => entries.length > 0);
    return { groups: groupQuestions(updates.data.filter(({ id }) => shown.has(id)), faults), fresh: open.filter((id) => !known.has(id)) };
  }, [updates.data, repairs.data, hidden, known]);
  const takeIn = () => setKnown(new Set([...known, ...fresh]));
  if (arrived && groups?.length === 0 && fresh.length > 0) takeIn(); // nothing stands there that could move
  const failed = [updates, repairs].find(({ data, error }) => error && !data);

  return (
    <Page title="Questions" actions={
      <div className="updates-questions-top">
        <span role="status">{groups && fresh.length > 0 && <Button small onClick={() => { takeIn(); document.querySelector<HTMLElement>("h1")?.focus(); }}>{fresh.length.toLocaleString("en-US")} new {fresh.length === 1 ? "question" : "questions"}</Button>}</span>
        <MenuButton label="More" entries={[undo]} />
      </div>
    }>
      <NotSavedNote change={change} />
      {failed ? <Note kind="bad" action={<Button small onClick={() => void failed.refetch()}>Try again</Button>}>{messageOf(failed.error)}</Note>
        : !groups || !arrived ? <LoadingRows label="Loading the questions" />
          : groups.length === 0 ? <Empty icon="check" title="No open questions" />
            : <LargePicture>{groups.map((group) => <GroupOf key={group.id} group={group} onAnswer={answer} />)}</LargePicture>}
    </Page>
  );
}

function GroupOf({ group, onAnswer }: { group: Group; onAnswer: OnAnswer }) {
  const [count, setCount] = useState(FIRST);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  const { id, title, reason, summary, questions, suggested } = group;
  // With a suggestion everything is ticked, and `ticked` has what was taken out.
  const picked = new Set(questions.map((question) => question.id).filter((one) => ticked.has(one) !== suggested)); // answered ones are gone
  const marked = suggested ? ticked : picked;
  const { all, none } = picked.size > 0 ? group.some(picked) : group;
  // Somebody else answered what was ticked. The buttons must not mean all the others then.
  const gone = suggested ? 0 : ticked.size - picked.size;
  const isLost = gone > 0 && picked.size === 0;
  const words = (label: string) => (picked.size > 0 && picked.size < questions.length ? someText(label, picked.size) : label);
  const heading = `questions-${id}`;
  const press = ({ label, send }: Choice) => {
    setTicked(new Set());
    onAnswer(send, label);
    document.querySelector<HTMLElement>("h1")?.focus();
  };
  const list = (
    <>
      <List label={title}>
        {questions.slice(0, count).map((question) => (
          <QuestionRow
            key={question.id}
            question={question}
            onAnswer={(...given) => {
              setTicked(new Set([...marked].filter((one) => one !== question.id)));
              onAnswer(...given);
            }}
            tick={questions.length > 1 ? { checked: picked.has(question.id), onChange: (isOn) => setTicked(new Set(isOn !== suggested ? [...marked, question.id] : [...marked].filter((one) => one !== question.id))) } : undefined}
          />
        ))}
      </List>
      {questions.length > count && <Button small wide look="quiet" onClick={() => setCount(count + MORE)}>Show {Math.min(MORE, questions.length - count)} more</Button>}
    </>
  );
  return (
    <section className="updates-questions" aria-labelledby={heading}>
      <div className="updates-questions-head">
        <div>
          <h2 id={heading}>{title} <small>{questions.length.toLocaleString("en-US")}</small></h2>
          {summary.length > 0 && <p className="small"><NowAfter outcomes={[{ changes: summary }]} /></p>}
          {reason && <p className="small">{capital(reason)}</p>}
        </div>
        {gone > 0 && (
          <p className="small" role="status">
            {gone === 1 ? "1 that you ticked was" : `${gone} that you ticked were`} answered elsewhere. {isLost && <Button small onClick={() => setTicked(new Set())}>OK</Button>}
          </p>
        )}
        {questions.length > 1 && !isLost && (!suggested || picked.size > 0) && (
          <div className="updates-questions-all">
            {all && <Button small onClick={() => press(all)}>{words(all.label)}</Button>}
            <Button small look="quiet" onClick={() => press(none)}>{words(none.label)}</Button>
          </div>
        )}
      </div>
      {suggested && questions.length > 1 ? <Fold title={`Show the ${counted(questions.length, "card")}`}>{list}</Fold> : list}
    </section>
  );
}

/** The next question takes the place of the answered one, so the focus goes there. */
function nextFocus(button: HTMLElement): void {
  const row = button.closest("li");
  const next = row?.nextElementSibling ?? row?.previousElementSibling;
  setTimeout(() => (next?.isConnected ? next.querySelector<HTMLElement>(".updates-question-do button") : document.querySelector<HTMLElement>("h1"))?.focus({ preventScroll: true }));
}

interface QuestionRowProps {
  question: Question;
  onAnswer: OnAnswer;
  /** To answer several of a group together. */
  tick: { checked: boolean; onChange: (checked: boolean) => void } | undefined;
}

function QuestionRow({ question, onAnswer, tick }: QuestionRowProps) {
  const { card, name, detail, stays, owned, texts, reason, images, yes, no, onCard } = question;
  const [chosen, setChosen] = useState<readonly number[]>(images.length === 1 ? images : []);
  const [comparing, setComparing] = useState(false);
  const [looking, setLooking] = useState(false);
  const scan = scanOf(question, useQuery(overviewQuery).data?.scans ?? []);
  const answer = ({ label, send }: Choice) => (event: MouseEvent<HTMLElement>) => {
    nextFocus(event.currentTarget);
    onAnswer(images.length > 0 ? withImages(send, chosen) : send, label, name);
  };
  const nowAfter = <NowAfter outcomes={withPictures(question, chosen)} />;
  const buttons = (
    <>
      {onCard && card !== undefined && <ButtonLink small to={cardAddress(card)}>Open card<span className="sr">, {name}</span></ButtonLink>}
      {yes.map((choice) => <Button key={choice.label} small disabled={images.length > 0 && chosen.length === 0} onClick={answer(choice)}>{choice.label}<span className="sr">, {name}</span></Button>)}
      <Button small look="quiet" onClick={answer(no)}>{no.label}<span className="sr">, {name}</span></Button>
    </>
  );
  return (
    <Row
      select={tick && { name: `${name}${detail ? `, ${detail}` : ""}`, ...tick }}
      before={<Thumb picture={card === undefined ? undefined : cardPicture(card)} />}
      title={name}
      {...(card !== undefined && { to: cardAddress(card) })}
      detail={<span className="updates-question-detail">{stays}{nowAfter}{owned && <span>{owned}</span>}{reason && <span>{capital(reason)}</span>}</span>}
      actions={
        <span className="updates-question-do">
          {images.length > 1 && (
            <span className="updates-question-images" role="group" aria-label={`Artworks of ${name}`}>
              {images.map((image, at) => (
                <button key={image} type="button" aria-pressed={chosen.includes(image)} aria-label={`Artwork ${at + 1}`} onClick={() => setChosen(chosen.includes(image) ? chosen.filter((one) => one !== image) : [...chosen, image])}>
                  <img src={cardPicture(image)} alt="" loading="lazy" />
                </button>
              ))}
            </span>
          )}
          {images.length === 1 && <span className="updates-question-images"><img src={cardPicture(images[0]!)} alt="The new artwork" loading="lazy" /></span>}
          {scan && <Button small look="quiet" onClick={() => setLooking(true)}><Icon name="camera" />Your card<span className="sr">, {name}</span></Button>}
          {texts && <Button small look="quiet" onClick={() => setComparing(true)}>Compare<span className="sr">, {name}</span></Button>}
          {buttons}
          {scan && (
            <Dialog open={looking} onClose={() => setLooking(false)} title={name} wide>
              <p>{stays}{nowAfter}</p>
              <div className="updates-question-scan">
                <figure><img src={`/api/v1/card-scans/${scan.scan_id}/picture?size=full`} alt={`Your card, ${scan.set_code}`} /><figcaption><Icon name="camera" /> Your card</figcaption></figure>
                <figure><CatalogPicture card={card!} /><figcaption>Catalog picture</figcaption></figure>
              </div>
            </Dialog>
          )}
          {texts && (
            <Dialog open={comparing} onClose={() => setComparing(false)} title={name} wide>
              <div className="updates-question-texts">
                <section><h3>Mine</h3><p>{texts.mine}</p></section>
                <section><h3>New</h3><p>{texts.theirs}</p></section>
              </div>
            </Dialog>
          )}
        </span>
      }
    />
  );
}

/** If the large picture is not there yet the small one stands in, and without any it says so. */
function CatalogPicture({ card }: { card: number }) {
  const [failed, setFailed] = useState(0);
  const address = [cardPicture(card, "large"), cardPicture(card)][failed];
  return address ? <img key={address} src={address} alt="From the catalog" onError={() => setFailed(failed + 1)} /> : <p className="small">No picture yet</p>;
}

const capital = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);
