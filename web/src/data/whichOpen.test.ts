import { beforeEach, expect, test } from "vitest";

import { savingEnded, savingStarted } from "./lastUndo";
import { fileRenamed } from "./renames";
import { backTo, choosing, openFile, openHere, page, replacedBy, without } from "./whichOpen";

beforeEach(() => {
  delete page.shown;
  delete page.chosen;
  delete page.left;
});

test("a page stays with its collection when another device chooses one, until it is gone or somebody chooses here", () => {
  const files = ["A.json", "B.json", "C.json"];
  expect(openHere({ collection: "B.json" }, files)).toBe("B.json");
  page.shown = "B.json";
  expect(openHere({ collection: "C.json" }, files)).toBe("B.json");
  expect(openHere({ collection: "C.json" }, undefined)).toBe("B.json");
  expect(openHere({ collection: "C.json" }, ["A.json", "C.json"])).toBe("C.json");
  page.chosen = "New.json"; // made a moment ago, the list does not have it yet
  expect(openHere({ collection: "New.json" }, files)).toBe("B.json");
  expect(openHere({ collection: "New.json" }, [...files, "New.json"])).toBe("New.json");
});

const seemsGone = () => Object.assign(page, { shown: "B.json", chosen: undefined, left: { gone: "A.json", next: "B.json" } });
test("a page goes back to the one that only had a new name, unless somebody chose another one", () => {
  seemsGone();
  expect(backTo("C.json", "D.json")).toBeUndefined(); // another one was renamed
  expect(backTo("A.json", "New.json")).toBeDefined();
  expect(openHere({ collection: "New.json" }, ["B.json", "New.json"])).toBe("New.json");
  expect(backTo("A.json", "Newer.json")).toBeUndefined(); // only once
  seemsGone();
  page.shown = "C.json"; // chosen here since
  expect(backTo("A.json", "New.json")).toBeUndefined();
  seemsGone();
  page.chosen = "B.json"; // stays on purpose
  expect(backTo("A.json", "New.json")).toBeUndefined();
  expect(page.shown).toBe("B.json");
});

test("a page does not go back once something was changed, or a form was opened, in the one shown since", () => {
  seemsGone();
  savingStarted();
  savingEnded(true);
  expect(backTo("A.json", "New.json")).toBeUndefined();
  const [before, since] = [{}, {}] as Element[];
  seemsGone();
  expect(backTo("A.json", "New.json", since)).toBeUndefined();
  expect(backTo("A.json", "New.json")).toBeUndefined(); // nor when it is closed
  expect(page.shown).toBe("B.json");
  seemsGone();
  page.left!.window = before!;
  expect(backTo("A.json", "New.json", before)).toBeDefined();
});

test("the last choice is open while it exists, then the one before it, then the first by name", () => {
  expect(openFile({ collection: "B.json" }, ["A.json", "B.json"])).toBe("B.json");
  expect(openFile({ collection: "Gone.json", former_collections: ["Gone too.json", "C.json", "B.json"] }, ["A.json", "B.json", "C.json"])).toBe("C.json");
  expect(openFile({ collection: "Gone.json" }, ["Zeta.json", "beta.json", "Alpha.json"])).toBe("Alpha.json");
  expect(openFile({ collection: null }, ["b.json", "A.json"])).toBe("A.json");
  expect(openFile({ collection: "B.json" }, [])).toBeNull();
  expect(openFile({ collection: "B.json" }, undefined)).toBe("B.json"); // its cards do not wait for the list
  expect(openFile(undefined, undefined)).toBeUndefined();
});

test("without a choice the page stays with the one it shows, but a choice comes first", () => {
  expect(openFile({ collection: null }, ["A.json", "B.json"], "B.json")).toBe("B.json");
  expect(openFile({ collection: "Gone.json" }, ["A.json", "B.json"], "B.json")).toBe("A.json");
});

test("a new name is followed, also if the server does not have it yet", () => {
  fileRenamed("Old.json", "New.json");
  expect(openFile({ collection: "Old.json" }, ["A.json", "New.json"])).toBe("New.json");
  expect(replacedBy({ collection: "Old.json" }, ["A.json", "New.json"])).toBeUndefined();
});

test("a choice remembers the one before, and a deletion goes back to it", () => {
  const files = ["A.json", "B.json", "C.json"];
  const first = choosing({ collection: null }, "C.json", files);
  expect(first).toEqual({ collection: "C.json", former_collections: ["A.json"], replaced_collection: null });
  const second = choosing(first, "B.json", files);
  expect(second.former_collections).toEqual(["C.json", "A.json"]);
  const after = without(second, "B.json", files);
  expect(after).toEqual({ collection: "C.json", former_collections: ["A.json"], replaced_collection: "B.json" });
  expect(without(second, "A.json", files)).toEqual({}); // another one is open
  expect(replacedBy(after, ["A.json", "C.json"])).toBe("B.json");
  expect(replacedBy(second, ["A.json", "C.json"])).toBe("B.json"); // before the server has said so
  expect(replacedBy(second, files)).toBeUndefined();
  const sample = { collection: "Sample Collection.json" };
  expect(without(sample, "Sample Collection.json", ["A.json", "Sample Collection.json"])).toMatchObject({ collection: "A.json", replaced_collection: null });
  expect(without(sample, "Sample Collection.json", ["A.json", "B.json", "Sample Collection.json"])).toMatchObject({ replaced_collection: "Sample Collection.json" });
});
