import type { Library } from "./library";
import type { ExactPrinting } from "./query/pictures";
import { splitSetCode } from "./setCodes";

/** The exact printing of a stack, as pictures are matched. */
export function printingOfStack(library: Library, stack: number): ExactPrinting {
  const { stacks, printings, rarities, languages } = library;
  const printing = stacks.printing[stack]!;
  return {
    set_code: stacks.code[stack]!,
    rarity: rarities[printings.rarity[printing]!]!.label,
    language: languages[stacks.language[stack]!]!,
    first_edition: stacks.firstEdition[stack]!,
    image_id: printings.image[printing]!,
  };
}

/** A line of the catalog nobody owns: the language its code names, and unlimited. */
export function printingOfCatalog(library: Library, printing: number): ExactPrinting {
  const { printings, rarities, vocabulary } = library;
  const code = printings.code[printing]!;
  const [, region] = splitSetCode(code, vocabulary.regions);
  return {
    set_code: code,
    rarity: rarities[printings.rarity[printing]!]!.label,
    language: vocabulary.regions[region] ?? "EN",
    first_edition: false,
    image_id: printings.image[printing]!,
  };
}
