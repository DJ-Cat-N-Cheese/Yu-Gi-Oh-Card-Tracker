const AGAIN_MS = 16;

/**
 * A part of the app that is loaded later, together with its styles. Safari says that a style sheet has come, but uses
 * none of them while another one is still on its way: a window then stands below the page without any style, and flies
 * in from the corner once the last sheet is there. Other browsers use each at once, so nobody waits there.
 */
export async function styled<Module>(loading: Promise<Module>): Promise<Module> {
  const module = await loading;
  while (isUnused()) await new Promise((go) => setTimeout(go, AGAIN_MS));
  return module;
}

function isUnused(): boolean {
  const used = new Set<StyleSheet>(document.styleSheets);
  return [...document.querySelectorAll<HTMLLinkElement>('link[rel="stylesheet"]')].some(({ sheet }) => sheet && !used.has(sheet));
}
