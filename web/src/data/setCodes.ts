export type Regions = Readonly<Record<string, string>>;

/** Prefix, region letters and number of a set code: `LOB-DE001` is `["LOB", "DE", "001"]`. */
export function splitSetCode(code: string, regions: Regions): [prefix: string, region: string, number: string] {
  const dash = code.indexOf("-");
  if (dash < 0) return [code, "", ""];
  const prefix = code.slice(0, dash);
  const rest = code.slice(dash + 1);
  const region = [rest.slice(0, 2), rest.slice(0, 1)].find((letters) => letters !== "" && Object.hasOwn(regions, letters)) ?? "";
  return rest.length > region.length ? [prefix, region, rest.slice(region.length)] : [prefix, "", rest];
}

/**
 * The code on a card of this language: `LOB-EN001` in German is `LOB-DE001`, and `LOB-E001` is `LOB-G001`. A code
 * without a region is the same in every language. As `transform_set_code` on the server.
 */
export function codeForLanguage(code: string, language: string, regions: Regions): string {
  const [prefix, region, number] = splitSetCode(code, regions);
  if (!region) return code;
  const letter = region.length === 1 ? Object.keys(regions).find((key) => key.length === 1 && regions[key] === language) : undefined;
  return `${prefix}-${letter ?? language}${number}`;
}

/** The code without its region, so that prints of all languages are equal: `LOB-DE001` becomes `LOB-001`. */
export function withoutRegion(code: string, regions: Regions): string {
  const [prefix, region, number] = splitSetCode(code, regions);
  return region ? `${prefix}-${number}` : code;
}
