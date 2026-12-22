import { expect, test } from "vitest";

import { setTimes } from "./data";

const renamed = (set: string, renamed_to: string | null, at: string) => ({ set, renamed_to, at });
const corrected = (set: string, name: string, data: { name?: string; date?: string }, at: string) => ({ set, renamed_to: null, name, corrected: data, at });

test("a set has the time of its last change by hand, also under a later code or name", () => {
  const time = setTimes([
    corrected("LOB", "Legend", { date: "2002-03-08" }, "1"), corrected("LOB", "Legend", { name: "The Legend" }, "2"),
    corrected("LOB", "Anniversary", { date: "2023-07-13" }, "3"), renamed("LOB", "LGD", "4"), corrected("LGD", "Anniversary", { name: "25 Years" }, "5"),
    renamed("GONE", null, "6"),
  ]);
  expect(["The Legend", "25 Years"].map((name) => time({ code: "LGD", name }))).toEqual(["4", "5"]);
  expect([time({ code: "LOB", name: "Legend" }), time({ code: "GONE", name: "Gone" })]).toEqual(["", ""]);
});
