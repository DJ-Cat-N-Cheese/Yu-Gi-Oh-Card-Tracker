import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import committed from "../../../src/web/dist/index.html?raw";
import { errorFacts, left, note, notes, reached } from "./report";

const sent: { url: string; body: { events: { page?: string; kind: string }[]; dropped: number; sent: number } }[] = [];
let answer = 204;
let later = Date.now();

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime((later += 10_000_000));
  vi.stubGlobal("window", { addEventListener: () => undefined });
  vi.stubGlobal("document", { querySelector: () => ({ src: "http://x/assets/index-Ab3dE.js" }), cookie: "" });
  vi.stubGlobal("location", { pathname: "/decks/My%20secret%20deck", origin: "http://x" });
  vi.stubGlobal("fetch", (url: string, init: { body: string }) => {
    sent.push({ url, body: JSON.parse(init.body) });
    return answer === 0 ? Promise.reject(new TypeError("away")) : Promise.resolve(new Response(null, { status: answer }));
  });
  sent.length = 0;
  notes.length = 0;
  left.out = 0;
  answer = 204;
});
afterEach(async () => {
  notes.length = 0;
  await vi.advanceTimersByTimeAsync(300_000);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const settle = async (ms: number) => {
  await vi.dynamicImportSettled();
  await vi.advanceTimersByTimeAsync(ms);
};

describe("reports of the page", () => {
  it("leaves names out of the address and names no text of an error", async () => {
    const error = Object.assign(new TypeError("Quorra is not in http://host/secret"), { stack: "TypeError: Quorra\n    at x (http://host:8090/assets/CardPage-a1.js:3:17)" });
    expect(errorFacts(error)).toEqual({ error: "TypeError", file: "CardPage-a1.js", line: 3, column: 17 });
    expect(errorFacts("Quorra")).toEqual({ error: "other" });
    expect(errorFacts({ name: "Sekritdeck" })).toEqual({ error: "other" });
    note("page-error", errorFacts(error));
    await settle(5000);
    expect(sent[0]!.body).toMatchObject({ sent: expect.any(Number) });
    expect(sent[0]!.body.events[0]).toMatchObject({ kind: "page-error", page: "/decks/*" });
    expect(JSON.stringify(sent[0]!.body)).not.toMatch(/Quorra|secret|host/);
  });

  it("does not ask again and again when the server is away, and sends when it answers", async () => {
    answer = 0;
    note("change-not-sent");
    await settle(5000);
    await settle(3_600_000);
    expect(sent).toHaveLength(1);
    answer = 204;
    reached();
    await settle(5000);
    expect(sent).toHaveLength(2);
    expect(notes).toHaveLength(0);
  });

  it("sends a few times a minute at most and keeps a bounded number", async () => {
    for (let i = 0; i < 1000; i++) note("move", { ms: i });
    expect(notes).toHaveLength(200);
    expect(left.out).toBe(800);
    await settle(59_000);
    expect(sent.length).toBeLessThanOrEqual(4);
    expect(sent[0]!.body.dropped).toBe(800);
  });
});

// Loaded in the test: the part reads the page's script as it loads.
const buildOf = async (src: string) => (await import("./reportSender")).buildOf(src);

describe("the build a page says it is", () => {
  it("is the name of its main file, in the release build and in the one of the browser tests", async () => {
    expect(await buildOf("http://x/assets/Be4904r0.js")).toBe("Be4904r0");
    expect(await buildOf("http://x/assets/index-Ab3-_.js")).toBe("Ab3-_");
    expect(await buildOf("http://x/src/main.tsx")).toBe("dev");
    expect(await buildOf("")).toBe("dev");
  });

  it("is for the committed pages what the server says of them", async () => {
    // The server reads the same file by the same words: tests/test_field_log.py.
    const file = /<script type="module"[^>]* src="\/assets\/([^"]+)\.js"/.exec(committed)![1]!;
    expect(await buildOf(`http://x/assets/${file}.js`)).toBe(file.replace(/^index-/, ""));
  });
});
