import { useState } from "react";

import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Flag } from "../../ui/Flag";
import type { Details, Field, Said } from "./answer";

interface TraitsProps {
  details: Details;
  said: Said;
  needs: readonly Field[];
  /** The answer is one of a few words; then the open part is asked there. */
  words: boolean;
  library: Library | undefined;
  onSay: (said: Said) => void;
}

/** Language, edition and condition in a line; fields for what is open, and for all of it after "Change". */
export function Traits({ details, said, needs, words, library, onSay }: TraitsProps) {
  const [changing, setChanging] = useState(false);
  const { vocabulary, storages = [] } = library ?? {};
  const isOpen = (part: "language" | "edition") => details.open.includes(part);
  const asksLanguage = !words && (isOpen("language") || needs.includes("language"));
  const asksEdition = !words && isOpen("edition");
  const language = said.language ?? (isOpen("language") ? undefined : details.language);
  const edition = said.first_edition ?? (isOpen("edition") ? undefined : details.first_edition);
  const condition = said.condition ?? details.condition;
  return (
    <div className="review-traits">
      <p>
        {language && !asksLanguage && <><Flag language={language} /> {vocabulary?.languages.find(({ id }) => id === language)?.label ?? language}{!said.language && details.derived.includes("language") && <small> from the set code</small>}</>}
        {typeof edition === "boolean" && !asksEdition && <span>{edition ? "1st Edition" : "Unlimited"}</span>}
        <span>{vocabulary?.conditions.find(({ id }) => id === condition)?.label ?? condition}</span>
        {!changing && <Button look="quiet" small onClick={() => setChanging(true)}>Change</Button>}
      </p>
      {(changing || asksLanguage || asksEdition) && (
        <div className="review-fields">
          {(asksLanguage || (changing && !words)) && (
            <div data-open={asksLanguage || undefined}>
              <Select label="Language" value={language ?? ""} error={needs.includes("language") ? "Choose one" : undefined} onChange={({ target }) => onSay({ language: target.value })}>
                {!language && <option value="" disabled>Not read</option>}
                {vocabulary?.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
              </Select>
            </div>
          )}
          {(asksEdition || (changing && !words)) && (
            <div data-open={asksEdition || undefined}>
              <Select label="Edition" value={edition === undefined || edition === null ? "" : edition ? "first" : "unlimited"} error={needs.includes("edition") ? "Choose one" : undefined} onChange={({ target }) => onSay({ first_edition: target.value === "first" })}>
                {typeof edition !== "boolean" && <option value="" disabled>Not read</option>}
                <option value="unlimited">Unlimited</option>
                <option value="first">1st Edition</option>
              </Select>
            </div>
          )}
          {changing && (
            <>
              <Select label="Condition" value={condition} onChange={({ target }) => onSay({ condition: target.value as NonNullable<Said["condition"]> })}>
                {(vocabulary?.conditions ?? [{ id: condition, label: condition }]).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
              </Select>
              <Select label="Storage" value={said.storage ?? details.storage ?? ""} onChange={({ target }) => onSay({ storage: target.value })}>
                <option value="">No storage</option>
                {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
              </Select>
              <Select label="Copies" value={`${said.quantity ?? details.quantity}`} onChange={({ target }) => onSay({ quantity: Number(target.value) })}>
                {[...new Set([...Array.from({ length: 10 }, (_, index) => index + 1), details.quantity])].map((count) => <option key={count} value={count}>{count}</option>)}
              </Select>
            </>
          )}
        </div>
      )}
    </div>
  );
}
