import { useState } from "react";

import type { Library } from "../../data/library";
import { positionWords } from "../../data/positions";
import { Button } from "../Button";
import { Select } from "../Field";
import { Flag } from "../Flag";
import { Stepper } from "../Stepper";
import type { Details, Said } from "./answer";

interface TraitsProps {
  details: Details;
  said: Said;
  /** The edition that is confirmed together with the printing, if nobody changes it here. */
  likely: boolean | undefined;
  /** The language of a whole answer of the scanner, confirmed with it. */
  likelyLanguage: string | null;
  /** Several cards get this answer: each of them is one card. */
  together: boolean;
  library: Library | undefined;
  onSay: (said: Said) => void;
  /** Where the card goes stands in the line too, with this position. */
  place?: string;
}

/** Language, edition and condition in a line, and fields for all of it after "Change". What is open is asked when it is needed. */
export function Traits({ details, said, likely, likelyLanguage, together, library, onSay, place }: TraitsProps) {
  const [changing, setChanging] = useState(false);
  const { vocabulary, storages = [] } = library ?? {};
  const isOpen = (part: "language" | "edition") => details.open.includes(part);
  const language = said.language ?? (isOpen("language") ? (likelyLanguage ?? undefined) : details.language);
  const edition = said.first_edition ?? (isOpen("edition") ? likely : details.first_edition);
  const toCheck = said.first_edition === undefined && likely !== undefined;
  const condition = said.condition ?? details.condition;
  const storage = said.storage ?? details.storage ?? "";
  return (
    <div className="review-traits">
      <p>
        {language && <><Flag language={language} /> {vocabulary?.languages.find(({ id }) => id === language)?.label ?? language}{!said.language && details.derived.includes("language") && <small> from the set code</small>}</>}
        {typeof edition === "boolean" && <span className={toCheck ? "review-check" : ""}>{edition ? "1st Edition" : "Unlimited"}{toCheck && ", please check"}</span>}
        <span>{vocabulary?.conditions.find(({ id }) => id === condition)?.label ?? condition}</span>
        {place !== undefined && storage && <span>{storage}{place && said.storage === undefined && `, ${positionWords(place)}`}</span>}
        {!changing && <Button look="quiet" small onClick={() => setChanging(true)}>Change</Button>}
      </p>
      {changing && (
        <div className="review-fields">
          <Select label="Language" value={language ?? ""} onChange={({ target }) => onSay({ language: target.value })}>
            {!language && <option value="" disabled>Not read</option>}
            {vocabulary?.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Select label="Edition" value={typeof edition === "boolean" ? (edition ? "first" : "unlimited") : ""} onChange={({ target }) => onSay({ first_edition: target.value === "first" })}>
            {typeof edition !== "boolean" && <option value="" disabled>Not read</option>}
            <option value="first">1st Edition</option>
            <option value="unlimited">Unlimited</option>
          </Select>
          <Select label="Condition" value={condition} onChange={({ target }) => onSay({ condition: target.value as NonNullable<Said["condition"]> })}>
            {(vocabulary?.conditions ?? [{ id: condition, label: condition }]).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Select label="Storage" value={storage} onChange={({ target }) => onSay({ storage: target.value })}>
            <option value="">No storage</option>
            {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
          </Select>
          {!together && <div className="review-copies"><span>Copies</span><Stepper label="Copies" min={1} max={100} value={said.quantity ?? details.quantity} onChange={(quantity) => onSay({ quantity })} /></div>}
        </div>
      )}
    </div>
  );
}
