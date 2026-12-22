import { type Browser, type BrowserContext, test as base } from "@playwright/test";

/** Runs in every page before its own code. Sound goes everywhere but to the speaker; the AudioContext runs as usual. */
function keepFromSpeaker(): void {
  const connect = AudioNode.prototype.connect as (this: AudioNode, ...to: unknown[]) => unknown;
  AudioNode.prototype.connect = function (this: AudioNode, ...to: unknown[]) {
    return to[0] instanceof AudioDestinationNode ? to[0] : connect.apply(this, to);
  } as typeof AudioNode.prototype.connect;
}

async function quiet(context: BrowserContext): Promise<BrowserContext> {
  await context.addInitScript(keepFromSpeaker);
  return context;
}

/**
 * All tests take `test` from here: Playwright mutes Chromium, but not WebKit, and somebody may sit at the computer.
 * It is done to the browser, so that a second one opened with `browser.newContext()` is quiet too.
 */
export const test = base.extend<object, { browser: Browser }>({
  page: async ({ page }, run) => {
    await run(page);
    // An answer still on its way would count as an error of no test. A page that its test closed has none.
    if (!page.isClosed()) await page.unrouteAll({ behavior: "ignoreErrors" });
  },
  browser: [
    async ({ browser }, use) => {
      const open = browser.newContext.bind(browser);
      browser.newContext = async (options) => quiet(await open(options));
      await use(browser);
    },
    { scope: "worker" },
  ],
});
