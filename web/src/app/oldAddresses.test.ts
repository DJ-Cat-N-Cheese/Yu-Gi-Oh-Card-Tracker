import { describe, expect, test } from "vitest";

import { PERHAPS_OLD } from "./nav";
import { localPath, newAddress } from "./oldAddresses";

describe("newAddress", () => {
  test.each([
    ["/collection", "/cards"],
    ["/collection/", "/cards"],
    ["/bulk_add", "/add"],
    ["/db_editor", "/catalog"],
    ["/storage?location=Blue%20Binder", "/storage/Blue%20Binder"],
    ["/storage?location=A%2FB&position=2-1&collection=Main.json", "/storage/A%2FB?at=2-1&open=Main.json"],
    ["/storage?location=", "/storage"],
    ["/decks?deck=Dragons.ydk", "/decks/Dragons"],
    ["/decks?deck=Dragons&group=Locals", "/decks/Locals/Dragons"],
    ["/decks?deck=Dragons&folder=Old/2020&view=stats", "/decks/Old/2020/Dragons?view=stats"],
    ["/decks?group=Locals", "/decks?in=Locals"],
    ["/storage?location=..", "/storage"],
    ["/storage?location=.&collection=Main.json", "/storage?open=Main.json"],
    ["/storage?location=...", "/storage/..."],
    ["/decks?deck=..", "/decks"],
    ["/decks?deck=Dragons&folder=../Old/./x", "/decks/Old/x/Dragons"],
    ["/purchases?order=..", "/money/purchases"],
    ["/playtest?p1=Dragons.ydk&p2=B.ydk", "/playtest?deck=Dragons.ydk"],
    ["/playtest?p1=Dragons.ydk&p1_group=Locals/A", "/playtest?deck=Locals%2FA%2FDragons.ydk"],
    ["/playtest?p1=Dragons&p1_group=main", "/playtest?deck=Dragons.ydk"],
    ["//", "/"],
    ["//evil.example/cards", "/"],
    ["/purchases", "/money/purchases"],
    ["/purchases?order=42", "/money/purchases/42"],
    ["/login", "/"],
    ["/login?next=/settings", "/settings"],
    ["/login?next=%2Fdecks%3Fdeck%3DDragons", "/decks/Dragons"],
    ["/login/callback?token=x&next=/cards", "/cards"],
  ])("%s -> %s", (before, after) => {
    expect(newAddress(before)).toBe(after);
    expect(before).toMatch(PERHAPS_OLD); // otherwise nobody asks
  });

  test.each(["/", "/cards", "/storage", "/storage/Blue", "/decks", "/sets", "/playtest?deck=A", "/history?actor=x", "/scan", "/import", "/settings"])(
    "%s stays",
    (address) => {
      expect(newAddress(address)).toBeUndefined();
      expect(address).not.toMatch(PERHAPS_OLD);
    },
  );
});

describe("localPath refuses other sites", () => {
  test.each(["//evil.example", "/\t/evil.example", "/\\evil.example", "https://evil.example", "javascript:alert(1)", "", "cards"])(
    "%j",
    (next) => {
      expect(localPath(next)).toBe("/");
      expect(newAddress(`/login?next=${encodeURIComponent(next)}`)).toBe("/");
    },
  );
});
