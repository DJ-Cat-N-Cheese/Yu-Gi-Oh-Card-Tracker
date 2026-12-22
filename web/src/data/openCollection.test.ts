import { expect, test } from "vitest";

import { collectionName, openFile } from "./openCollection";

test("the last choice is open while it exists, then the first collection", () => {
  expect(openFile({ collection: "B.json" }, ["A.json", "B.json"])).toBe("B.json");
  expect(openFile({ collection: "Gone.json" }, ["A.json"])).toBe("A.json");
  expect(openFile({ collection: null }, ["A.json"])).toBe("A.json");
  expect(openFile({ collection: "B.json" }, [])).toBeNull();
  expect(openFile({ collection: "B.json" }, undefined)).toBe("B.json"); // its cards do not wait for the list
  expect(openFile(undefined, undefined)).toBeUndefined();
});

test("a collection is called like its file", () => {
  expect(["My cards.json", "old.yaml", "v1.2.json"].map(collectionName)).toEqual(["My cards", "old", "v1.2"]);
});

test("after a sample collection the one before it opens again", () => {
  const last = { collection: "Sample Collection.json", choices: { "sample.before": "B.json" } };
  expect(openFile(last, ["A.json", "B.json"])).toBe("B.json");
  expect(openFile(last, ["A.json", "B.json", "Sample Collection.json"])).toBe("Sample Collection.json"); // brought back
  expect(openFile(last, ["A.json"])).toBe("A.json");
  expect(openFile({ ...last, collection: "Gone.json" }, ["A.json", "B.json"])).toBe("A.json");
});
