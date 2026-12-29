import { expect, test } from "vitest";

import { readable } from "./duel";

test("the log speaks of players and the graveyard", () => {
  expect(readable("Duel started (A vs B; P1 first; 8000 LP).")).toBe("Duel started (A vs B; Player 1 first; 8000 LP).");
  expect(readable("Moved Iron Golem from hand to GY.")).toBe("Moved Iron Golem from hand to the graveyard.");
  expect(readable("Sent Iron Golem from hand to the GY.")).toBe("Sent Iron Golem from hand to the graveyard.");
});
