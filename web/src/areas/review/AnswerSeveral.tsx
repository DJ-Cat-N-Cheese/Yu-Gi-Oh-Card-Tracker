import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { useOpenLibrary } from "../../data/openLibrary";
import { cardsOf } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import type { Answer, Question } from "../../ui/question/answer";
import { groupsQuery, useAnswer } from "../../ui/question/data";

interface AnswerSeveralProps {
  items: readonly Question[] | undefined;
  onClose: () => void;
  onDone: (ids: string[]) => void;
}

/** One answer for several cards: all of them or none, and never against what was read clearly. The server checks both. */
export function AnswerSeveral({ items, onClose, onDone }: AnswerSeveralProps) {
  const form = useId();
  const answer = useAnswer((ids) => {
    onDone(ids);
    onClose();
  }, onClose);
  return (
    <Dialog
      open={items !== undefined} onClose={onClose} title={`Answer ${cardsOf(items?.length ?? 0)}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={answer.busy}>Answer {cardsOf(items?.length ?? 0)}</Button></>}
    >
      {items && <Form id={form} items={items} onAnswer={(what) => answer.run({ items, answer: what })} />}
      <NotSavedNote change={answer} />
    </Dialog>
  );
}

function Form({ id, items, onAnswer }: { id: string; items: readonly Question[]; onAnswer: (answer: Answer) => void }) {
  const { library } = useOpenLibrary();
  const { data: groups = [] } = useQuery(groupsQuery);
  const [language, setLanguage] = useState("");
  const [edition, setEdition] = useState("");
  const [rarity, setRarity] = useState("");
  const [tried, setTried] = useState(false);
  const open = (part: Question["open"][number]) => items.some((item) => item.open.includes(part));
  // Only a rarity that every one of these cards can have.
  const lists = items.map(({ id: one }) => groups.find((group) => group.items.some((item) => item.id === one))?.rarities ?? []);
  const rarities = lists.reduce((both, list) => both.filter((name) => list.includes(name)));
  const alone = (["card", "printing", "artwork"] as const).filter(open);
  const wrong = (part: "language" | "edition" | "rarity", value: string) => (tried && open(part) && !value ? "Choose one" : undefined);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (alone.length > 0 || (open("language") && !language) || (open("edition") && !edition) || (open("rarity") && !rarity)) return;
    onAnswer({ ...(language && { language }), ...(edition && { first_edition: edition === "first" }), ...(rarity && { rarity }) });
  };
  if (alone.length > 0) return <form id={id} onSubmit={submit}><p>Some of these cards need a look on their own: card, set code or artwork is open. Select cards that only miss rarity, edition or language.</p></form>;
  return (
    <form id={id} className="review-hand" onSubmit={submit}>
      {open("rarity") && (
        <Select label="Rarity" value={rarity} error={wrong("rarity", rarity)} hint={rarities.length === 0 ? "These cards have no rarity in common" : undefined} onChange={({ target }) => setRarity(target.value)}>
          <option value="" disabled>Choose</option>
          {rarities.map((name) => <option key={name} value={name}>{name}</option>)}
        </Select>
      )}
      {open("edition") && (
        <Select label="Edition" value={edition} error={wrong("edition", edition)} onChange={({ target }) => setEdition(target.value)}>
          <option value="" disabled>Choose</option>
          <option value="unlimited">Unlimited</option>
          <option value="first">1st Edition</option>
        </Select>
      )}
      {open("language") && (
        <Select label="Language" value={language} error={wrong("language", language)} onChange={({ target }) => setLanguage(target.value)}>
          <option value="" disabled>Choose</option>
          {library?.vocabulary.languages.map(({ id: one, label }) => <option key={one} value={one}>{label}</option>)}
        </Select>
      )}
      {!open("rarity") && !open("edition") && !open("language") && <p>Each of them becomes one more copy.</p>}
    </form>
  );
}
