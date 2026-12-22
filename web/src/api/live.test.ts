import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ConnectionError } from "./errors";
import { LiveChannel, type LiveEvent, type LivePosition, TOPICS } from "./live";

class FakeSocket extends EventTarget {
  sent: unknown[] = [];
  closed = false;
  send = (text: string) => void this.sent.push(JSON.parse(text));
  close = () => void (this.closed = true);
  opens = () => this.dispatchEvent(new Event("open"));
  says = (event: LiveEvent) => this.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(event) }));
  ends = (code = 1006) => this.dispatchEvent(Object.assign(new Event("close"), { code }));
}

const HERE: LivePosition = { server_id: "one", seq: 4 };
const own = (type: string, seq: number, server_id = "one"): LiveEvent => ({ seq, topic: "live", type, data: { server_id } });
const news = (seq: number): LiveEvent => ({ seq, topic: "jobs", type: "changed", data: {} });

function setUp() {
  const sockets: FakeSocket[] = [];
  const handlers = { event: vi.fn(), resync: vi.fn(), refused: vi.fn() };
  const tools = {
    connect: () => {
      sockets.push(new FakeSocket());
      return sockets.at(-1) as unknown as WebSocket;
    },
    poll: vi.fn((_position: LivePosition, _topics: string[], _signal: AbortSignal) => new Promise<never>(() => {})),
    isAway: vi.fn(async () => false),
    isHidden: vi.fn(() => false),
  };
  return { sockets, handlers, tools, channel: new LiveChannel(tools, handlers), last: () => sockets.at(-1)! };
}

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

test("reads on after an interruption where it stopped", async () => {
  const { sockets, handlers, channel, last } = setUp();
  channel.start(HERE);
  last().opens();
  expect(last().sent).toEqual([{ subscribe: TOPICS, resume: HERE }]);
  last().says(own("ready", 4));
  last().says(news(5));
  last().says(own("beat", 7));
  expect(handlers.event).toHaveBeenCalledTimes(1);
  last().ends();
  await vi.advanceTimersByTimeAsync(499);
  expect(sockets).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  last().opens();
  expect(last().sent).toEqual([{ subscribe: TOPICS, resume: { server_id: "one", seq: 7 } }]);
  last().says(own("resync", 0, "two")); // the server was restarted
  expect(handlers.resync).toHaveBeenCalledTimes(1);
  sockets[0]!.says(news(99)); // a late word on the old connection
  last().ends();
  await vi.advanceTimersByTimeAsync(500);
  last().opens();
  expect(last().sent).toMatchObject([{ resume: { server_id: "two", seq: 0 } }]);
});

test("a silent connection is replaced, a lively one is not", async () => {
  const { sockets, channel, last } = setUp();
  channel.start(HERE);
  last().says(own("ready", 4));
  await vi.advanceTimersByTimeAsync(20_000);
  channel.wake();
  expect(sockets).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(6_000);
  channel.wake(); // the laptop slept
  expect(sockets).toHaveLength(2);
  expect(sockets[0]!.closed).toBe(true);
  last().says(own("ready", 4));
  await vi.advanceTimersByTimeAsync(45_600);
  expect(sockets).toHaveLength(3);
});

test("without the server it waits to be woken, and that is no failure of the WebSocket", async () => {
  const { sockets, tools, channel, last } = setUp();
  channel.start(HERE);
  tools.isAway.mockResolvedValue(true);
  for (let time = 0; time < 4; time++) {
    last().ends();
    await vi.advanceTimersByTimeAsync(60_000);
    channel.wake();
  }
  expect(sockets).toHaveLength(5);
  expect(tools.poll).not.toHaveBeenCalled();
});

test("asks with waiting requests where a WebSocket does not get through", async () => {
  const { sockets, handlers, tools, channel, last } = setUp();
  channel.start(HERE);
  last().ends();
  await vi.advanceTimersByTimeAsync(500);
  tools.poll.mockResolvedValueOnce({ ...HERE, seq: 6, resync: false, events: [news(5), news(6)] } as never);
  tools.poll.mockRejectedValueOnce(new ConnectionError());
  last().ends();
  await vi.advanceTimersByTimeAsync(1_000);
  expect(handlers.event).toHaveBeenCalledTimes(2);
  expect(tools.poll.mock.calls.map(([position]) => position.seq)).toEqual([4, 6]);
  await vi.advanceTimersByTimeAsync(500);
  expect(tools.poll).toHaveBeenCalledTimes(3);
  expect(sockets).toHaveLength(2);
  channel.stop();
  expect(tools.poll.mock.calls[2]![2].aborted).toBe(true);
});

test("a refused session is reported, and nothing goes on after stop", async () => {
  const { sockets, handlers, channel, last } = setUp();
  channel.start(HERE);
  last().says(own("ready", 4));
  last().ends(1008);
  channel.stop(); // because nobody is signed in
  await vi.advanceTimersByTimeAsync(60_000);
  expect(handlers.refused).toHaveBeenCalledTimes(1);
  expect(sockets).toHaveLength(1);
});

test("waiting requests stop while nobody looks at the page, and go on where they were", async () => {
  const { tools, channel, last } = setUp();
  channel.start(HERE);
  for (const wait of [500, 1000]) {
    last().ends();
    await vi.advanceTimersByTimeAsync(wait);
  }
  expect(tools.poll).toHaveBeenCalledTimes(1);
  channel.hide();
  expect(tools.poll.mock.calls[0]![2].aborted).toBe(true);
  tools.isHidden.mockReturnValue(true);
  channel.wake(); // the network is back, but the page is still in the background
  expect(tools.poll).toHaveBeenCalledTimes(1);
  tools.isHidden.mockReturnValue(false);
  channel.wake();
  expect(tools.poll).toHaveBeenCalledTimes(2);
  expect(tools.poll.mock.calls[1]![0]).toEqual(HERE);
});
