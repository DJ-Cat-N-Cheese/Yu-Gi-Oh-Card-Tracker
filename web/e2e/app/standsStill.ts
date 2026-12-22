import type { Page, Route } from "@playwright/test";

/**
 * Nothing that changes data may move once it can be pressed: whoever aims at "One less" must not hit the line below.
 * Each answer of the server is held back once, until everything else is there; what moves when it arrives is named.
 */
interface Watched {
  movedControls: Map<string, number>;
  seenControls: number;
}

/** In the page: remembers where each control stood when it could first be pressed, and what is no longer there. */
function watch(): void {
  const first = new WeakMap<Element, { x: number; y: number }>();
  const all = window as unknown as Watched;
  const moved = (all.movedControls = new Map<string, number>());
  all.seenControls = 0;
  // Goes into the page as text, so nothing can stand outside.
  // oxlint-disable-next-line unicorn/consistent-function-scoping
  const nameOf = (element: Element): string => {
    const row = element.closest("li, tr, [role=row], [role=listitem]")?.textContent?.trim().slice(0, 25) ?? "";
    const own = element.getAttribute("aria-label") ?? (element as HTMLInputElement).labels?.[0]?.textContent ?? element.textContent ?? "";
    return `${element.closest("[role=dialog]") ? "window: " : ""}${own.trim().slice(0, 40) || element.className}${row ? ` [${row}]` : ""}`;
  };
  const look = () => {
    requestAnimationFrame(look);
    // What fades or slides in is not where it will be, and nobody aims at it yet.
    if (document.getAnimations().some((one) => one.playState === "running" && one.effect?.getComputedTiming().endTime !== Infinity)) return;
    for (const element of document.querySelectorAll("#content :is(button, input, select, textarea, [role=button]), [role=dialog] :is(button, input, select, textarea)")) {
      if ((element as HTMLButtonElement).disabled || element.closest("[role=region] [role=dialog], [inert], [aria-hidden=true]")) continue;
      const box = element.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const inWindow = element.closest("[role=dialog]") !== null;
      const now = { x: box.left + (inWindow ? 0 : window.scrollX), y: box.top + (inWindow ? 0 : window.scrollY) };
      const before = first.get(element);
      if (!before) {
        first.set(element, now);
        all.seenControls += 1;
      }
      else {
        const by = Math.round(Math.hypot(now.x - before.x, now.y - before.y));
        const name = nameOf(element);
        if (by > 2 && by > (moved.get(name) ?? 0)) moved.set(name, by);
      }
    }
  };
  requestAnimationFrame(look);
}

/** `/api/v1/cards/1001/prices?day=1` and the same for another card are one kind of answer; all pictures are one too. */
function kindOf(address: string): string | undefined {
  const { pathname } = new URL(address);
  if (/\/(images?|pictures?|thumbs?|flags|symbols)\b.*\.(jpg|png|webp|avif|svg)$|\/images?\//.test(pathname)) return "pictures";
  if (!pathname.startsWith("/api/") || /events|session$/.test(pathname)) return undefined;
  return pathname.replace("/api/v1", "");
}

const watched = new WeakSet<Page>();

export interface Moved {
  late: string;
  what: string;
  by: number;
}

/**
 * `open`: opens the window that is meant; the answers are then only held back from there on.
 * `only`: which kinds are held back, one after the other; as a list also those that are asked for when the page has long been still.
 */
export async function whatMoves(page: Page, address: string, open?: (page: Page) => Promise<void>, only?: ((kind: string) => boolean) | readonly string[]): Promise<{ found: Moved[]; seen: number }> {
  if (!watched.has(page)) await page.addInitScript(watch);
  watched.add(page);
  const seen = new Set<string>();
  let most = 0;
  let held: string | undefined;
  let isOn = false;
  let waiting: (() => void)[] = [];
  let busy = 0;
  let last = Date.now();
  const answer = async (route: Route) => {
    const kind = kindOf(route.request().url()); // also what is sent with POST, such as a deck to be counted
    if (!kind || !isOn) return route.fallback();
    seen.add(kind);
    if (kind === held) await new Promise<void>((go) => waiting.push(go));
    return route.fallback().catch(() => undefined);
  };
  await page.route("**/*", answer);
  page.on("request", () => ((busy += 1), (last = Date.now())));
  const done = () => ((busy = Math.max(0, busy - 1)), (last = Date.now()));
  page.on("requestfinished", done);
  page.on("requestfailed", done);
  // What the page before had asked for is broken off without a word once a new one comes; a new address alone breaks nothing off.
  let isNew = false;
  page.on("request", (request) => (isNew ||= request.isNavigationRequest() && request.frame() === page.mainFrame()));
  page.on("framenavigated", (frame) => {
    if (isNew && frame === page.mainFrame()) [busy, isNew] = [0, false];
  });
  const quiet = async () => {
    const until = Date.now() + 3500; // less than a page waits for an answer (useArrived): after that it may move
    // One request may stay open: the stream of events.
    while (Date.now() < until && (Date.now() - last < 350 || busy > waiting.length + 1)) await page.waitForTimeout(50);
  };
  const load = async (kind: string | undefined) => {
    held = kind;
    isOn = open === undefined;
    busy = 0;
    await page.goto(address);
    if (open) {
      await quiet();
      isOn = true;
      await open(page).catch(() => undefined);
    }
    await quiet();
    if (kind && Array.isArray(only)) for (const until = Date.now() + 6000; waiting.length === 0 && Date.now() < until;) await page.waitForTimeout(50);
    for (const go of waiting) go();
    waiting = [];
    held = undefined;
    await quiet();
    await page.waitForTimeout(150);
    most = Math.max(most, await page.evaluate(() => (window as unknown as Watched).seenControls));
    return page.evaluate(() => [...(window as unknown as Watched).movedControls]);
  };
  const all: Moved[] = [];
  const add = (late: string, found: [string, number][]) => all.push(...found.map(([what, by]) => ({ late, what, by })));
  add("nothing", await load(undefined));
  const kinds = typeof only === "function" ? [...seen].filter(only) : (only ?? [...seen]);
  for (const kind of kinds) add(kind, await load(kind));
  await page.unroute("**/*", answer);
  return { found: all, seen: most };
}
