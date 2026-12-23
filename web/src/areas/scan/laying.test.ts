import { beforeEach, expect, test, vi } from "vitest";

import { laying } from "./laying";

beforeEach(() => {
  vi.stubGlobal("URL", { createObjectURL: () => "blob:1", revokeObjectURL: vi.fn() });
});

test("a line stands at once, gets its picture, and keeps its key when the session has the card", async () => {
  laying.add("p.1", Promise.resolve(new Blob(["x"])));
  expect(laying.now()).toMatchObject([{ key: "p.1", picture: undefined }]);
  await Promise.resolve();
  expect(laying.now()).toMatchObject([{ picture: "blob:1" }]);
  laying.became("p.1", "i1");
  expect(laying.keyOf("i1")).toBe("p.1");
  laying.became("p.1", "i2"); // a second picture, which turned out to be another line
  expect(laying.keyOf("i2")).toBe("i2"); // two lines never have one key
  laying.gone("p.1");
  laying.became("p.1", "i3"); // after that the line belongs to the session
  expect(laying.keyOf("i3")).toBe("i3");
  expect(laying.now()).toEqual([]);
});

test("a picture that cannot be made or is refused for good leaves no line", async () => {
  laying.add("p.2", Promise.reject(new Error("no memory")));
  laying.add("p.3", Promise.resolve(new Blob(["x"])));
  await new Promise((resolve) => setTimeout(resolve));
  laying.became("p.3", undefined);
  expect(laying.now()).toEqual([]);
});
