import type { Frame, Page, Request, Route } from "@playwright/test";

/**
 * Nothing that changes data may move once it can be pressed: whoever aims at "One less" must not hit the line below.
 * Each answer of the server is held back once, until everything else is there; what moves when it arrives is named.
 */
interface Watched {
  movedControls: Map<string, number>;
  seenControls: number;
  frame: number;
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
    all.frame = requestAnimationFrame(look);
    // What fades or slides in is not where it will be, and nobody aims at it yet.
    if (document.getAnimations().some((one) => one.playState === "running" && one.effect?.getComputedTiming().endTime !== Infinity)) return;
    for (const element of document.querySelectorAll("#content :is(button, input, select, textarea, [role=button]), [role=dialog] :is(button, input, select, textarea)")) {
      if ((element as HTMLButtonElement).disabled || element.closest("[role=region] [role=dialog], [inert], [aria-hidden=true]")) continue;
      if (!element.checkVisibility()) continue; // WebKit gives what is in a closed part a place all the same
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
        if (by <= 2) continue;
        const name = nameOf(element);
        if (by > (moved.get(name) ?? 0)) moved.set(name, by);
      }
    }
  };
  all.frame = requestAnimationFrame(look);
}

/** `/api/v1/cards/1001/prices?day=1` and the same for another card are one kind of answer; all pictures are one too. */
function kindOf(address: string): string | undefined {
  const { pathname } = new URL(address);
  if (/\/(images?|pictures?|thumbs?|flags|symbols)\b.*\.(jpg|png|webp|avif|svg)$|\/images?\//.test(pathname)) return "pictures";
  if (!pathname.startsWith("/api/") || /events|session$/.test(pathname)) return undefined;
  return pathname.replace("/api/v1", "");
}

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
  const watcher = await page.addInitScript(watch);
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
  // A new document cancels outstanding requests. A change of address alone does not.
  let isNew = false;
  const start = (request: Request) => {
    busy += 1;
    last = Date.now();
    isNew ||= request.isNavigationRequest() && request.frame() === page.mainFrame();
  };
  const done = () => ((busy = Math.max(0, busy - 1)), (last = Date.now()));
  const navigated = (frame: Frame) => {
    if (isNew && frame === page.mainFrame()) [busy, isNew] = [0, false];
  };
  page.on("request", start);
  page.on("requestfinished", done);
  page.on("requestfailed", done);
  page.on("framenavigated", navigated);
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
    const result = await page.evaluate(() => {
      const current = window as unknown as Watched;
      // Do not leave a frame examining the old document during the next navigation.
      cancelAnimationFrame(current.frame);
      return { count: current.seenControls, moves: [...current.movedControls] };
    });
    most = Math.max(most, result.count);
    return result.moves;
  };
  const all: Moved[] = [];
  const add = (late: string, found: [string, number][]) => all.push(...found.map(([what, by]) => ({ late, what, by })));
  try {
    add("nothing", await load(undefined));
    const kinds = typeof only === "function" ? [...seen].filter(only) : (only ?? [...seen]);
    for (const kind of kinds) add(kind, await load(kind));
    return { found: all, seen: most };
  } finally {
    for (const go of waiting) go();
    page.off("request", start);
    page.off("requestfinished", done);
    page.off("requestfailed", done);
    page.off("framenavigated", navigated);
    await watcher.dispose();
    await page.unroute("**/*", answer);
  }
}
