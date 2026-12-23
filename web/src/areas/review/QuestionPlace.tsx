import { type RefObject, useEffect, useRef } from "react";

import { messageOf } from "../../api/errors";
import { Button } from "../../ui/Button";
import { Loading } from "../../ui/Loading";
import { Empty } from "../../ui/Page";
import { useKeys } from "../../ui/useKeys";
import type { Question } from "../../ui/question/answer";
import { FromProduct } from "../../ui/question/FromProduct";
import { OneQuestion, type OneQuestionProps } from "../../ui/question/OneQuestion";
import { type EditionForAll, useQuestion } from "../../ui/question/useQuestion";

interface PlaceProps {
  id: string;
  question: Question;
  members: readonly Question[] | undefined;
  isAnswered: OneQuestionProps["isAnswered"];
  edition: EditionForAll;
  onDone: (ids: string[]) => void;
  onNext: (() => void) | undefined;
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
export function QuestionPlace({ id, question, ...rest }: PlaceProps) {
  const { details, shown, isOld } = useQuestion(id, question.revision);
  const place = useRef<HTMLElement>(null);
  // To discard a card nobody has to wait for its choices.
  useKeys({ Delete: shown || rest.discarding ? undefined : () => rest.onDiscard(rest.members ?? [question]) });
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
