import type { CopyTraits } from "../data/library";

interface Mark {
  /** What is shown. */
  sign: string;
  /** What it is called in full, on hover and when read out. */
  name: string;
}

/** The only place that decides how language, condition, edition and storage of a copy look. */
function marksOf({ language, condition, firstEdition, storage, position }: CopyTraits, unusualOnly: boolean): Mark[] {
  const marks: (Mark | false | undefined)[] = [
    (!unusualOnly || language.id !== "EN") && { sign: language.label, name: language.label },
    (!unusualOnly || condition.id !== "Near Mint") && { sign: condition.short, name: condition.label },
    firstEdition && { sign: "1st", name: "1st edition" },
    storage !== undefined && !unusualOnly && { sign: storage ?? "No storage", name: storage ?? "No storage" },
    !!position && !unusualOnly && { sign: position, name: position },
  ];
  return marks.filter((mark) => !!mark);
}

/** What makes these copies different from others. `unusualOnly`: only what is not English, near mint and unlimited. */
export function CopyMarks({ traits, unusualOnly = false }: { traits: CopyTraits; unusualOnly?: boolean }) {
  const marks = marksOf(traits, unusualOnly);
  return marks.map(({ sign, name }, index) => (
    <span key={name} data-tip={sign === name ? undefined : name}>
      {index > 0 && " · "}
      {sign === name ? sign : <><span aria-hidden="true">{sign}</span><span className="sr">{name}</span></>}
    </span>
  ));
}
