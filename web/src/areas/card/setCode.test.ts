import { expect, test } from "vitest";

import { readCode } from "./setCode";

test.each([[" lob-en001 ", "LOB-EN001"], ["lob en001", "LOB-EN001"], ["LOB–EN001", "LOB-EN001"], ["301-051", "301-051"], ["LOB", undefined], ["", undefined], ["LOB-", undefined]])(
  "the typed code %j is %j", (typed, code) => expect(readCode(typed)).toBe(code));

test.each([["db14", "DB14"], [" DB14 ", "DB14"], ["DB15", undefined], ["Odd code", "Odd code"]])(
  "%j is taken if the catalog or the copy has it", (typed, code) => expect(readCode(typed, (one) => ["DB14", "Odd code"].includes(one))).toBe(code));
