import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";

import { messageOf } from "../../api/errors";
import { banListQuery, banListsQuery, limitsOf, limitWord } from "../../data/banLists";
import { manifestQuery, textsQuery } from "../../data/catalog";
import type { Library } from "../../data/library";
import { LINK_ARROWS } from "../../data/query/filter";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import type { IconShape } from "../../ui/icons";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Segmented } from "../../ui/Segmented";
import { fullCardQuery, textLanguageQuery } from "./queries";

const isNumber = (value: number | null | undefined): value is number => typeof value === "number";
/** -1 is a question mark on the card. */
const shown = (value: number): string => (value < 0 ? "?" : String(value));
const AS_BUTTONS = 4;
const languageName = new Intl.DisplayNames(["en"], { type: "language" });

/** The text in every language that is on the server, and every value of the card. */
export function CardTextTab({ library, card }: { library: Library; card: number }) {
  const { cards } = library;
  const catalog = useQuery(manifestQuery).data?.catalog;
  const languages = catalog?.languages ?? ["en"];
  const settings = useQuery(textLanguageQuery);
  const [chosen, setLanguage] = useState<string>();
  const language = chosen ?? (settings.data && languages.includes(settings.data) ? settings.data : "en");
  const { data, error, refetch } = useQuery({ ...textsQuery(catalog?.version ?? "", language), enabled: catalog !== undefined && (chosen !== undefined || !settings.isPending) });
  const full = useQuery(fullCardQuery(cards.id[card]!)).data;
  const text = data?.text[card];
  const translated = data?.name[card];
  const options = languages.map((one) => ({ value: one, label: languageName.of(one) ?? one }));
  const arrows = cards.arrows[card]!;
  const { [card]: attack } = cards.attack;
  const { [card]: defense } = cards.defense;
  return (
    <div className="card-part">
      {languages.length > 1 && (languages.length <= AS_BUTTONS
        ? <Segmented label="Language of the text" value={language} options={options} onChange={setLanguage} />
        : <Select label="Language of the text" value={language} onChange={(event) => setLanguage(event.target.value)}>{options.map((one) => <option key={one.value} value={one.value}>{one.label}</option>)}</Select>)}
      {error && !data && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The text could not be loaded. {messageOf(error)}</Note>}
      {!data && !error && <Loading lines={4} label="Loading the text" />}
      {data && (
        <div lang={language}>
          {language !== "en" && translated && <h3>{translated}</h3>}
          <p className="card-text">{text || (language === "en" ? "There is no text for this card." : "There is no text in this language.")}</p>
        </div>
      )}
      <dl className="card-details">
        <Fact label="Type">{full?.typeline?.join(", ") || [cards.race[card], cards.type[card]].filter(Boolean).join(", ")}</Fact>
        {cards.attribute[card] && <Fact label="Attribute">{cards.attribute[card]}</Fact>}
        {isNumber(cards.level[card]) && <Fact label={/xyz/i.test(cards.type[card]!) ? "Rank" : "Level"}>{shown(cards.level[card])}</Fact>}
        {isNumber(cards.link[card]) && <Fact label="Link number">{shown(cards.link[card])}</Fact>}
        {arrows.length > 0 && <Fact label="Link arrows"><LinkArrows arrows={arrows} /></Fact>}
        {isNumber(cards.scale[card]) && <Fact label="Pendulum scale, left and right">{shown(cards.scale[card])}</Fact>}
        {isNumber(attack) && <Fact label="ATK">{shown(attack)}</Fact>}
        {isNumber(defense) && <Fact label="DEF">{shown(defense)}</Fact>}
        {cards.archetype[card] && <Fact label="Archetype">{cards.archetype[card]}</Fact>}
        <Fact label="Card number">{String(cards.id[card]).padStart(8, "0")}</Fact>
        <Fact label="Ban list"><span className="card-limits"><OnList library={library} card={card} family="TCG" /><OnList library={library} card={card} family="Genesys" /></span></Fact>
      </dl>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}

/** What the newest official list says about the card. The word before it is there from the start, so nothing moves. */
function OnList({ library, card, family }: { library: Library; card: number; family: "TCG" | "Genesys" }) {
  const lists = useQuery(banListsQuery);
  const newest = lists.data?.find((list) => list.family === family && list.newest && !list.own);
  const list = useQuery({ ...banListQuery(newest?.name ?? ""), enabled: newest !== undefined });
  const limits = list.data && limitsOf(library, list.data);
  const id = library.cards.id[card]!;
  const points = limits?.points?.(id);
  const word = limits && limitWord(limits.allowed(id));
  const failed = (lists.isError && !lists.data) || (list.isError && !list.data);
  return (
    <span>
      {family} {!limits ? (failed ? "could not be loaded" : lists.data && !newest ? "not there yet" : "…")
        : points !== undefined ? <b className={points > 0 ? "card-limit" : undefined}>{points} {points === 1 ? "point" : "points"}</b>
          : word ? <b className="card-limit">{word}</b> : "not limited"}
    </span>
  );
}

const ARROW: Record<string, IconShape> = {
  "Top-Left": "M17 17L7 7M7 15V7h8", Top: "M12 19V5M6 11l6-6 6 6", "Top-Right": "M7 17L17 7M9 7h8v8", Left: "M19 12H5M11 6l-6 6 6 6",
  Right: "M5 12h14M13 6l6 6-6 6", "Bottom-Left": "M17 7L7 17M7 9v8h8", Bottom: "M12 5v14M6 13l6 6 6-6", "Bottom-Right": "M7 7l10 10M9 17h8V9",
};

/** Eight arrows around a small card, those the card has in colour; read out as words. */
export function LinkArrows({ arrows }: { arrows: readonly string[] }) {
  return (
    <span className="card-arrows">
      <span className="sr">{arrows.map((arrow) => arrow.toLowerCase().replace("-", " ")).join(", ")}</span>
      {LINK_ARROWS.map((arrow, index) => (
        <span key={arrow} aria-hidden="true" className={arrows.includes(arrow) ? "on" : undefined} style={{ gridArea: `${Math.floor((index + (index > 3 ? 1 : 0)) / 3) + 1} / ${((index + (index > 3 ? 1 : 0)) % 3) + 1}` }}>
          <Icon name={ARROW[arrow]!} />
        </span>
      ))}
    </span>
  );
}
