import { expect, test } from "vitest";

import { collectionName } from "./openCollection";

test("a collection is called like its file", () => {
  expect(["My cards.json", "old.yaml", "v1.2.json"].map(collectionName)).toEqual(["My cards", "old", "v1.2"]);
});
