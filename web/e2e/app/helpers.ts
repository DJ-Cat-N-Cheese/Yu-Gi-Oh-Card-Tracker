import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";

import { test } from "../quiet";

declare const process: { pid: number }; // no Node types are installed

const WEB = { "X-OpenYuGi-Client": "web" };

/** The account of the test server, see e2e/server.py. */
export const ACCOUNT = { username: "admin", password: "fictional-password" };

export async function signIn(page: Page): Promise<void> {
  const answer = await page.request.post("/api/v1/session", { data: ACCOUNT, headers: WEB });
  expect(answer.status()).toBe(200);
}

/** Sign in without the form, then open `address`. */
export async function openSignedIn(page: Page, address: string): Promise<void> {
  await signIn(page);
  await page.goto(address);
  await expect(page.locator("h1")).toBeVisible();
}

export interface TestCopy {
  card_id: number;
  set_code: string;
  rarity: string;
  variant_id?: string;
  quantity?: number;
  condition?: string;
  language?: string;
  first_edition?: boolean;
  storage_location?: string;
  storage_position?: string;
  purchase_price?: number;
  purchase_date?: string;
}

/**
 * A collection and last choices for this test alone; all tests share one server. Call it before the page opens.
 * Returns the file name.
 */
export async function ownCollection(page: Page, name: string, copies: TestCopy[] = [], storages: string[] = []): Promise<string> {
  const file = await makeCollection(page, name, copies, storages);
  await ownPreferences(page, { collection: file });
  return file;
}

let made = 0;
export async function makeCollection(page: Page, name: string, copies: TestCopy[] = [], storages: string[] = []): Promise<string> {
  await signIn(page);
  const own = `${name} ${test.info().project.name} ${process.pid} ${made++}`;
  const path = `/collections/${encodeURIComponent(own)}.json`;
  await change(page, "POST", "/collections", { name: own });
  for (const storage of storages) await change(page, "POST", `${path}/storage`, { name: storage, type: "Binder" });
  if (copies.length > 0) await change(page, "POST", `${path}/batch`, { operations: copies.map((copy) => ({ op: "add", quantity: 1, not_in_catalog: true, ...copy })) });
  return `${own}.json`;
}

/** Something changes behind the back of the page: another device, the scanner, an agent. */
export async function change(page: Page, method: string, path: string, data: unknown): Promise<void> {
  const undo = renaming(page, method, path, data);
  const answer = await page.request.fetch(`/api/v1${path}`, { method, data, headers: WEB });
  if (!answer.ok()) undo();
  expect(answer.ok(), await answer.text()).toBe(true);
}

/** What the stand-in below remembers, for each browser. */
const remembered = new WeakMap<object, Record<string, unknown>>();

/** The choice follows a new name, as on the server (`collection_renamed`). Before the request is sent: the page may ask
 * as soon as the list has the new name. The answer takes it back, for a rename that was refused. */
function renaming(page: Page, method: string, path: string, data: unknown): () => void {
  const from = /^\/collections\/([^/]+)\/rename$/.exec(path)?.[1];
  const stored = remembered.get(page.context());
  if (method !== "POST" || !from || !stored) return () => undefined;
  const [old, before] = [decodeURIComponent(from), { ...stored }];
  const now = (file: unknown) => (file === old ? `${(data as { new_name: string }).new_name.replace(/\.json$/, "")}.json` : file);
  Object.assign(stored, { collection: now(stored.collection), ...(stored.former_collections ? { former_collections: (stored.former_collections as unknown[]).map(now) } : {}) });
  return () => void Object.assign(stored, { collection: before.collection, former_collections: before.former_collections });
}

export async function ownPreferences(page: Page, start: Record<string, unknown>): Promise<void> {
  const stored: Record<string, unknown> = { cards: {}, new_copies: {}, ...start };
  remembered.set(page.context(), stored);
  await page.context().route("**/api/v1/preferences", async (route) => {
    const changes = (route.request().method() === "PATCH" ? route.request().postDataJSON() : {}) as Record<string, unknown>;
    // As the server does: which ones were open before.
    const [was, former] = [stored.collection, (stored.former_collections ?? []) as unknown[]];
    if (changes.collection) Object.assign(stored, { former_collections: [...new Set([was, ...former])].filter((one) => one && one !== changes.collection), replaced_collection: null });
    for (const [key, value] of Object.entries(changes)) stored[key] = typeof value === "object" && value !== null ? { ...(stored[key] as object), ...value } : value;
    await route.fulfill({ json: stored });
  });
  await page.context().route(/\/api\/v1\/collections\/[^/?]+\/rename$/, async (route) => {
    const request = route.request();
    const undo = renaming(page, request.method(), new URL(request.url()).pathname.replace("/api/v1", ""), request.postDataJSON());
    const answer = await route.fetch();
    if (!answer.ok()) undo();
    return route.fulfill({ response: answer });
  });
  // The page deletes the open one: the one before it is open now, and what was open is remembered.
  await page.context().route(/\/api\/v1\/collections\/[^/?]+(\?|$)/, async (route) => {
    const gone = decodeURIComponent(new URL(route.request().url()).pathname.split("/").at(-1)!);
    if (route.request().method() !== "DELETE" || gone !== stored.collection) return route.fallback();
    const answer = await route.fetch();
    if (answer.ok()) {
      const former = ((stored.former_collections ?? []) as unknown[]).filter((one) => one !== gone);
      Object.assign(stored, { collection: former[0] ?? null, former_collections: former.slice(1), replaced_collection: gone });
    }
    return route.fulfill({ response: answer });
  });
}

/** The mouse, all in one task: the page draws nothing in between. `escape`: pressed just before letting go. */
export async function dragAtOnce(page: Page, from: readonly [number, number], to: readonly [number, number], escape = false): Promise<void> {
  await page.evaluate(([start, end, isEscaped]) => {
    const steps = [["mousedown", start], ["mousemove", end], ["Escape", end], ["mouseup", end]] as const;
    for (const [name, [clientX, clientY]] of steps) {
      const all = { bubbles: true, cancelable: true };
      if (name !== "Escape") document.elementFromPoint(clientX, clientY)!.dispatchEvent(new MouseEvent(name, { ...all, clientX, clientY }));
      else if (isEscaped) document.body.dispatchEvent(new KeyboardEvent("keydown", { ...all, key: name, code: name }));
    }
  }, [from, to, escape] as const);
}

export async function middleOf(what: Locator): Promise<readonly [number, number]> {
  const box = (await what.boundingBox())!;
  return [box.x + box.width / 2, box.y + box.height / 2];
}

/** This page hears nothing of what other tests change at the same time, and does not load again because of it. */
export async function silent(page: Page): Promise<void> {
  await page.routeWebSocket(/\/api\/v1\/live/, () => undefined);
  await page.route("**/api/v1/live/poll*", (route) => route.abort());
}

/** Nothing on the page may be wider than the window. */
export async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const wide = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const scrolls = (element: Element): boolean =>
      element.parentElement !== null && (/auto|scroll|hidden/.test(getComputedStyle(element.parentElement).overflowX) || scrolls(element.parentElement));
    return [...document.querySelectorAll("body *")]
      .filter((element) => element.getBoundingClientRect().right > width + 1 && !scrolls(element))
      .map((element) => element.outerHTML.slice(0, 120));
  });
  expect(wide).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

/** `part`: only this part, e.g. an open list; the library hides the rest of the page while it is open. */
export async function expectAccessible(page: Page, part = "html"): Promise<void> {
  // What fades in has not its contrast yet.
  await page.waitForFunction(() => document.getAnimations().every((one) => one.playState !== "running" || one.effect?.getComputedTiming().endTime === Infinity));
  // Neither has what begins to fade in only now, e.g. the words at the mouse 400 ms after a press. For the check it is there at once.
  await page.evaluate(() => {
    const atOnce = new CSSStyleSheet();
    atOnce.replaceSync("*, ::before, ::after { transition-duration: 0s !important; } .card-summary { animation: none !important; }");
    document.adoptedStyleSheets.push(atOnce);
  });
  // The page object is the same; only the declared type of @axe-core/playwright is behind @playwright/test.
  const axe = new AxeBuilder({ page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"] }).include(part)
    // Two invisible elements of the library at the ends of an open window. They pass the focus on at once; in Safari
    // they need a role and have no name.
    .exclude("[data-base-ui-focus-guard]");
  const { violations } = await axe.analyze();
  await page.evaluate(() => void document.adoptedStyleSheets.pop());
  expect(violations.map(({ id, nodes }) => `${id}: ${nodes.map((node) => node.html.slice(0, 160)).join(" | ")}`)).toEqual([]);
}

export const isPhone = (page: Page): boolean => (page.viewportSize()?.width ?? 0) < 700;

/** For an answer that comes when the test says so. */
export function later(): { promise: Promise<void>; resolve: () => void } {
  const waiting: { resolve?: () => void } = {};
  const promise = new Promise<void>((resolve) => (waiting.resolve = resolve));
  return { promise, resolve: () => waiting.resolve?.() };
}

/** Let any closing window finish before checking what stayed open. */
export async function animationsDone(page: Page): Promise<void> {
  await page.evaluate(() => Promise.all(document.getAnimations().filter((one) => one.effect?.getComputedTiming().endTime !== Infinity).map((one) => one.finished.catch(() => undefined))));
}

/**
 * Taps just after one more element that `selector` matches has come, e.g. a row or a button: it is there and nobody has had
 * time to aim anew. Call it before it is made, and await it afterwards. The tap is made inside the page: a round trip can
 * take longer on a slow machine than the page holds a press.
 * `point`: where; else in the middle of what has come. `drawnIn`: the picture of it takes so long to draw, as on a slow
 * device, and the finger comes down meanwhile. `after`: the finger comes down so long after it is drawn; the page's own
 * timers that are shorter or longer come before or after it, also on a slow machine.
 */
export function tapAsItComes(page: Page, selector: string, point?: { x: number; y: number }, { drawnIn = 0, after = 0 } = {}): Promise<void> {
  return page.evaluate(({ selector: wanted, point: at, drawnIn: slow, after: pause }) => new Promise<void>((tapped) => {
    const before = document.querySelectorAll(wanted).length;
    const tap = () => {
      let { x, y } = at ?? { x: 0, y: 0 };
      if (!at) {
        const come = [...document.querySelectorAll(wanted)].at(-1)!;
        come.scrollIntoView({ block: "center" }); // not under a bar at an edge
        const box = come.getBoundingClientRect();
        [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
      }
      const target = document.elementFromPoint(x, y)!;
      const where = { clientX: x, clientY: y, bubbles: true, cancelable: true, composed: true, pointerType: "touch" };
      target.dispatchEvent(new PointerEvent("pointerdown", where));
      target.dispatchEvent(new PointerEvent("pointerup", where));
      target.dispatchEvent(new MouseEvent("click", { ...where, detail: 1 }));
      tapped();
    };
    const observer = new MutationObserver(() => {
      if (document.querySelectorAll(wanted).length <= before) return;
      observer.disconnect();
      if (!slow && !pause) return tap(); // at once
      requestAnimationFrame(() => {
        const end = performance.now() + slow;
        while (performance.now() < end);
        setTimeout(tap, pause || 30); // what was due meanwhile comes first, then the press that has waited
      });
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }), { selector, point, drawnIn, after });
}

/**
 * Waits until a press means what is there again, after rows have moved: the gliding is over, and a timer of the page has run
 * that is set once their new places are drawn and lasts as long as the page holds a press for the old ones (400 ms). The
 * page's own timer is the shorter way there, so it has run by then, also on a slow machine.
 */
export async function pressHeldNoMore(page: Page): Promise<void> {
  await animationsDone(page);
  await page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => setTimeout(() => setTimeout(done, 400)))));
}

/**
 * For a press that the page may hold back (the glide guard, a message over it): call before the page is opened, so that
 * it listens before anything of the page does. What it gives then says for a failed test what each press hit, what of it
 * arrived in the page, and what is open now.
 */
export async function hearPresses(page: Page): Promise<() => Promise<string>> {
  await page.addInitScript(() => {
    const heard: string[] = [];
    (window as unknown as { heard: string[] }).heard = heard;
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const name = (target: EventTarget | null) => {
      const one = target instanceof Element ? target.closest("button, a, input, [role^=menuitem]") ?? target : null;
      return one ? `${one.tagName} ${one.getAttribute("aria-label") ?? one.textContent?.slice(0, 40)}` : "?";
    };
    // On the window before anything of the page listens there; on the document only what was not held back.
    for (const [where, at] of [["pressed", window], ["arrived", window.document]] as const) {
      for (const type of ["pointerdown", "click"] as const) {
        at.addEventListener(type, (event) => heard.push(`${Math.round(performance.now())} ${where} ${type} ${name(event.target)}`), true);
      }
    }
  });
  return () => page.evaluate(() => [
    ...(window as unknown as { heard: string[] }).heard.slice(-12),
    `now ${Math.round(performance.now())}; open: ${[...document.querySelectorAll("[role=menu], [role=dialog], .toast")].map((one) => one.textContent?.slice(0, 80)).join(" / ") || "nothing"}`,
  ].join("\n"));
}

/** Waits for `what`, and says on failure what became of the presses. */
export async function expectShown(what: Locator, heard: () => Promise<string>): Promise<void> {
  await expect(what).toBeVisible().catch(async (error: Error) => { throw new Error(`${error.message}\n${await heard()}`); });
}
