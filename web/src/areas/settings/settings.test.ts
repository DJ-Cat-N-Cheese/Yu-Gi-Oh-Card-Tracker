import { expect, test } from "vitest";

import { type Checked, countsOf, dayWords, effectOf, type Key, keyWords } from "./data";

const key = (more: Partial<Key>): Key => ({ id: "1", name: "Claude", prefix: "oyg_4f", scope: "write", created_at: new Date().toISOString(), status: "active", ...more }) as Key;
const plan = (more: Partial<Checked>): Checked => ({ dry_run: true, mode: "replace", format_version: 1, include_images: true, bundle_counts: {}, current_counts: {}, files: 0, bytes: 0, added: {}, unchanged: 0, changed: {}, removed: {}, conflicts: [], ...more });

test("a key says what it may do, when it was used and when it ends", () => {
  expect(keyWords(key({}))).toBe("Read and change, created today, not used yet");
  expect(keyWords(key({ scope: "read", last_used_at: "2026-05-04T10:00:00Z", expires_at: "2027-03-01T12:00:00Z" }))).toBe("Read, used 4 May 2026, ends 1 March 2027");
  expect(keyWords(key({ last_used_at: "2026-05-04T10:00:00Z", expires_at: "2026-06-01T12:00:00Z", status: "expired" }))).toBe("Read and change, used 4 May 2026, ended 1 June 2026");
  expect(keyWords(key({ last_used_at: "2026-05-04T10:00:00Z", expires_at: "2027-03-01T12:00:00Z", revoked_at: "2026-05-05T12:00:00Z", status: "revoked" }))).toContain("revoked 5 May 2026");
  expect(dayWords(new Date(Date.now() - 86_400_000).toISOString())).toBe("yesterday");
});

test("a backup beside what is here, and what each way of restoring does", () => {
  const one = plan({ bundle_counts: { collections: 2, decks: 0, unknown: 5 }, current_counts: { decks: 3 }, added: { decks: 1200, db: 1 }, changed: { db: 2 }, removed: { decks: 4 } });
  expect(countsOf(one)).toEqual([{ label: "Collections", there: 2, here: 0 }, { label: "Decks", there: 0, here: 3 }]);
  expect(effectOf(one, "replace")).toBe("Adds 1,201 files, changes 2, removes 4.");
  expect(effectOf(one, "merge")).toBe("Adds 1,201 files. 2 that differ stay as they are here.");
});
