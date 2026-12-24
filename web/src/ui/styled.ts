const AGAIN_MS = 50;

/** Sheets that have come but are not used yet, and the copies that stand in for them. */
const copies = new Map<CSSStyleSheet, CSSStyleSheet>();

/**
 * A part of the app that is loaded later, together with its styles. Safari says that a style sheet has come, but uses
 * none of them while another one is still on its way: a window then stands below the page without any style, and flies
 * in from the corner once the last sheet is there. Until then a copy stands in, so that nobody waits for a sheet of
 * something else. Other browsers use each at once and never need one.
 */
export async function styled<Module>(loading: Promise<Module>): Promise<Module> {
  const module = await loading;
  const isFirst = copies.size === 0;
  for (const sheet of unused()) {
    if (copies.has(sheet)) continue;
    const copy = new CSSStyleSheet();
    copy.replaceSync([...sheet.cssRules].map((rule) => rule.cssText).join("\n"));
    copies.set(sheet, copy);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, copy];
  }
  if (isFirst && copies.size > 0) setTimeout(tidy, AGAIN_MS);
  return module;
}

function unused(): CSSStyleSheet[] {
  const used = new Set<StyleSheet>(document.styleSheets);
  return [...document.querySelectorAll<HTMLLinkElement>('link[rel="stylesheet"]')].flatMap(({ sheet }) => (sheet && !used.has(sheet) ? [sheet] : []));
}

/** Safari begins to use all sheets at the same moment; then no copy is needed any more. */
function tidy(): void {
  if (unused().length > 0) return void setTimeout(tidy, AGAIN_MS);
  const old = new Set(copies.values());
  copies.clear();
  document.adoptedStyleSheets = document.adoptedStyleSheets.filter((sheet) => !old.has(sheet));
}
