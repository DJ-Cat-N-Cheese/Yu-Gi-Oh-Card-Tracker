import { expect, test } from "vitest";

import { ALSO, findPlaces } from "./findPlaces";
import { AREAS } from "./nav";

const first = (text: string) => findPlaces(text)[0]?.to;

test("a page is found by its name, by what it is for, by its address and by its older name", () => {
  expect(first("sets")).toBe("/sets");
  expect(first("csv")).toBe("/import");
  expect(first("audit")).toBe("/history");
  expect(first("Bulk Add")).toBe("/add");
  expect(first("binders")).toBe("/storage");
  expect(findPlaces("binder").map(({ to }) => to)).toContain("/storage");
  expect(first("dashboard")).toBe("/");
  expect(first("edit card db")).toBe("/catalog");
  expect(first("/money/pur")).toBe("/money/purchases");
  expect(first("configuration")).toBe("/settings");
  expect(first("benchmark")).toBe("/scan/lab");
  expect(findPlaces(" ")).toEqual([]);
  expect(findPlaces("blue-eyes")).toEqual([]);
});

test("every page has such words, and no word belongs to a page that is gone", () => {
  const pages = AREAS.flatMap((area) => (area.pages.length > 0 ? area.pages : [area])).map(({ to }) => to);
  expect(Object.keys(ALSO).toSorted()).toEqual([...pages, "/scan/lab"].toSorted());
});
