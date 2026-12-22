import { expect, test } from "vitest";

import { collectionName, openFile } from "./openCollection";

test("the last choice is open while it exists, then the first collection", () => {
  expect(openFile("B.json", ["A.json", "B.json"])).toBe("B.json");
  expect(openFile("Gone.json", ["A.json"])).toBe("A.json");
  expect(openFile(null, ["A.json"])).toBe("A.json");
  expect(openFile("B.json", [])).toBeNull();
  expect(openFile("B.json", undefined)).toBe("B.json"); // its cards do not wait for the list
  expect(openFile(undefined, undefined)).toBeUndefined();
});

test("a collection is called like its file", () => {
  expect(["My cards.json", "old.yaml", "v1.2.json"].map(collectionName)).toEqual(["My cards", "old", "v1.2"]);
});
