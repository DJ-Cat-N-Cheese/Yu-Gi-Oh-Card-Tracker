import { useIsFetching, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import type { Library } from "../../data/library";
import { type Item, itemsQuery, sessionQuery, useUndoHere } from "../../data/scan";
import { Button } from "../Button";
import { Link } from "../Link";
import { Loading } from "../Loading";
import { NotSavedNote } from "../NotSavedNote";
import { Empty } from "../Page";
import { useKeys } from "../useKeys";
import { CardPictures } from "./CardPictures";
import { type Given, useDiscard } from "./data";
import { FromProduct } from "./FromProduct";
import { OneQuestion } from "./OneQuestion";
import { useEditions, useQuestion } from "./useQuestion";

interface QuestionInWindowProps {
  /** As it is shown: a later reading of the scanner is not in it until it is asked for. */
  item: Item;
  library: Library | undefined;
  /** Whether this card still waits, for "The same answer for all". */
  isOpen: (id: string) => boolean;
  /** `step`: what Undo takes back for this answer. */
  onAnswered: (given: Given | undefined, step: string | null | undefined) => void;
  /** To the next open card; this one stays open. Undefined: it is the only one. */
  onNext: (() => void) | undefined;
  /** `again`: to be scanned once more. */
  onDiscarded: (again: boolean) => void;
}

/** The question about one card in the window over the scanned cards: the same answers as in Review. */
export function QuestionInWindow({ item, library, isOpen, onAnswered, onNext, onDiscarded }: QuestionInWindowProps) {
  const { data: session } = useQuery(sessionQuery);
  const { edition, change } = useEditions(session);
  const again = useRef(false);
  const discard = useDiscard(() => onDiscarded(again.current));
  const { details, shown, isOld } = useQuestion(item.id, item.revision, true);
  const [answered, setAnswered] = useState<number>();
  const loading = useIsFetching({ queryKey: itemsQuery.queryKey }) > 0;
  const { undo } = useUndoHere(session, "scan"); // the window is part of the scan page
  useKeys({ z: undo }, true);
  // Answered: the list with the next question or with the finished card is on its way.
  const isWaiting = isOld || (answered === item.revision && loading);
  const props = {
    onDone: (_: string[], given?: Given, step?: string | null) => {
      setAnswered(item.revision);
      onAnswered(given, step);
    },
    onNext,
    onDiscard: (_: unknown, scanAgain?: boolean) => {
      again.current = scanAgain === true;
      discard.run([item]);
    },
    discarding: discard.busy,
    inWindow: { library, link: <Link className="review-more" to={`/review?card=${item.id}`}>Open in Review</Link> },
  };
  return (
    <section className="review-window" data-decision inert={isWaiting} aria-label="Question about this card">
      {shown && !isWaiting && <AskAloud key={`${shown.id} ${shown.question}`} />}
      {shown?.question === "product" ? <FromProduct details={shown} {...props} /> : shown ? (
        <OneQuestion details={shown} members={undefined} isAnswered={({ id }) => !isOpen(id)} edition={edition} {...props} />
      ) : (
        <>
          <CardPictures item={item} image={item.image_id} />
          {details.error ? <Empty icon="warning" title="This question could not be loaded" action={<Button onClick={() => void details.refetch()}>Try again</Button>}>{messageOf(details.error)}</Empty> : <Loading lines={5} label="Loading the choices" />}
        </>
      )}
      <NotSavedNote change={change} />
      <NotSavedNote change={discard} />
    </section>
  );
}

/** The next question: the button that was pressed is gone, so the question gets the focus and is read out. */
function AskAloud() {
  const place = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (document.activeElement === document.body || document.activeElement?.matches(".dialog")) place.current?.parentElement?.querySelector<HTMLElement>(".review-asks")?.focus({ preventScroll: true });
  }, []);
  return <span ref={place} hidden />;
}
