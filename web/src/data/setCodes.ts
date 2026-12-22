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

/** The code without its region, so that prints of all languages are equal: `LOB-DE001` becomes `LOB-001`. */
export function withoutRegion(code: string, regions: Regions): string {
  const [prefix, region, number] = splitSetCode(code, regions);
  return region ? `${prefix}-${number}` : code;
}
