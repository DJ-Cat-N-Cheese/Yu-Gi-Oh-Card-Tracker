import { expect, test } from "vitest";

import { readCode } from "./setCode";

test.each([[" lob-en001 ", "LOB-EN001"], ["lob en001", "LOB-EN001"], ["LOB–EN001", "LOB-EN001"], ["301-051", "301-051"], ["LOB", undefined], ["", undefined], ["LOB-", undefined]])(
  "the typed code %j is %j", (typed, code) => expect(readCode(typed)).toBe(code));
