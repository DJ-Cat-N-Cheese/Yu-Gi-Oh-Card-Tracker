import { type CopyTraits, isMissing, type Library, traitsOf } from "../../data/library";
import { codeForLanguage } from "../../data/setCodes";
import { type Schemas } from "./queries";

/** What the form of a copy holds. */
export interface CopyForm {
  printing: number;
  /** Instead of `printing`: what is on the card, if the catalog does not have this printing. */
  typed?: { code: string; rarity: string } | undefined;
  language: string;
  condition: string;
  firstEdition: boolean;
  /** Empty: in no storage. */
  storage: string;
  position: string;
  /** How many of the equal copies it is about. */
  quantity: number;
}

export function formOf(library: Library, stack: number): CopyForm {
  const { stacks } = library;
  const { language, condition, firstEdition, storage, position }: CopyTraits = traitsOf(library, stack);
  return {
    printing: stacks.printing[stack]!, language: language.id, condition: condition.id, firstEdition,
    storage: storage ?? "", position: position ?? "", quantity: stacks.quantity[stack]!,
  };
}

/** The code on the card after the change. One that stays as it is keeps its spelling. */
export function codeOf(library: Library, stack: number, form: CopyForm): string {
  if (form.typed) return form.typed.code;
  const before = formOf(library, stack);
  if (form.printing === before.printing && form.language === before.language) return library.stacks.code[stack]!;
  return codeForLanguage(library.printings.code[form.printing]!, form.language, library.vocabulary.regions);
}

const rarityOf = ({ printings, rarities }: Library, form: CopyForm): string => form.typed?.rarity ?? rarities[printings.rarity[form.printing]!]!.label;
const imageOf = ({ printings, cards }: Library, printing: number): number | null => printings.image[printing] ?? cards.images[printings.card[printing]!]![0] ?? null;

/** Another stack that is exactly like this one after the change; they would be counted together. */
export function equalStack(library: Library, stack: number, form: CopyForm, stacks: readonly number[]): number | undefined {
  const code = codeOf(library, stack, form);
  return stacks.find((other) => {
    if (other === stack || library.stacks.quantity[other]! <= 0) return false;
    const one = formOf(library, other);
    return (
      rarityOf(library, one) === rarityOf(library, form) && imageOf(library, one.printing) === imageOf(library, form.printing) && library.stacks.code[other] === code && one.language === form.language && one.condition === form.condition &&
      one.firstEdition === form.firstEdition && one.storage === form.storage && one.position === form.position.trim()
    );
  });
}

type Operation = Schemas["BatchRequest"]["operations"][number];
type Entry = Schemas["CollectionEntry"];

/** The change as one step on the server: cost, dates and scans stay with the copies, also if their printing was wrong. */
export function operationOf(library: Library, stack: number, form: CopyForm, entry: Schemas["EntryRefModel"]): Operation {
  const { stacks } = library;
  const before = formOf(library, stack);
  const code = codeOf(library, stack, form);
  const reprinted = code !== stacks.code[stack] || form.printing !== before.printing || rarityOf(library, form) !== rarityOf(library, before);
  return {
    op: "edit",
    entry,
    changes: {
      language: form.language, condition: form.condition as NonNullable<Entry["condition"]>, first_edition: form.firstEdition,
      storage_location: form.storage || null, storage_position: form.position.trim() || null,
    },
    ...(form.quantity < before.quantity && { copies: form.quantity }),
    ...(reprinted && {
      printing: {
        set_code: code, exact_code: true, not_in_catalog: form.typed !== undefined || isMissing(library, form.printing), rarity: rarityOf(library, form),
        image_id: imageOf(library, form.printing), // a typed one keeps the artwork that the copy has
      },
    }),
  };
}
