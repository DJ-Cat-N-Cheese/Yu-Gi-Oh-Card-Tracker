// A form stays open while another device opens or deletes a collection. If it asks for the open collection when it saves,
// or takes one from the page behind it, the change lands in the wrong one. `useFormCollection` keeps the right one.
import { globSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";

const src = resolve(import.meta.dirname, "../src");
const isForm = (code) => /<form\b|<(Form)?Dialog\b/.test(code);
const READS_OPEN = [
  /\{[^{}]*\bfile\b[^{}]*\}\s*=\s*useOpenCollection\(/, /useOpenCollection\([^)]*\)\s*\.file\b/, /\bopen\s*\??\.\s*file\b/, /\bopen:\s*\{[^}]*\bfile\b/,
  /\b(openNow|lastShown)\(/, /usePreferences\(\)\s*\??\.\s*collection\b/,
  /\{[^{}]*\bown\b[^{}]*\}\s*=\s*useOpenCollection\(/,
];
/** The same through a name of its own: `const chosen = useOpenCollection(); chosen.file`. */
const THROUGH = [
  [/\b(\w+)\s*=\s*useOpenCollection\(/, "(file|own)"],
  [/\b(\w+)\s*=\s*useOpenLibrary\(/, "open\\s*\\??\\.\\s*file"],
  [/\bopen:\s*(\w+)[^{}]*\}\s*=\s*useOpenLibrary\(/, "file"],
  [/\b(\w+)\s*=\s*usePreferences\(/, "collection"],
];
const through = (code) => THROUGH.flatMap(([name, part]) => [...code.matchAll(new RegExp(name, "g"))].map(([, one]) => new RegExp(`\\b${one}\\s*\\??\\.\\s*${part}\\b`)));
/** What a change names as its collection. */
const SENDS = /\bfilename:\s*file\b|\bapply_to:|\bsend\.add\(\{\s*file\b|\brun\(\{\s*file\b/;
// Two ways that end at the same place are one read.
const hits = (code, all) => new Set(all.flatMap((one) => [...code.matchAll(new RegExp(one, "g"))].map((found) => found.index + found[0].length))).size;
const readsOpen = (code) => (isForm(code) ? hits(code, [...READS_OPEN, ...through(code)]) : 0);
const isNotKept = (code) => (isForm(code) && !/\buseFormCollection\(/.test(code) ? hits(code, [SENDS]) : 0);

/** Looked at one by one: how often, and why nothing can land in another collection. */
const ALLOWED = {
  "app/DevComponents.tsx": [1, "only in development"],
  "areas/add/AddByHandPage.tsx": [8, "each addition is queued with the collection on the page at the press; its windows close with it"],
  "areas/add/NewCopiesDialog.tsx": [1, "the start of a choice that stands in the window"],
  "areas/add/WholePage.tsx": [1, "given to the form, which keeps it"],
  "areas/card/AddCopyDialog.tsx": [2, "stands in the window, and asks if it is gone"],
  "areas/cards/CollectionWindows.tsx": [1, "about the collection it names"],
  "areas/cards/MergePage.tsx": [1, "the start of a choice that stands in the form"],
  "areas/decks/DeckTools.tsx": [1, "a choice that stands in the window; nothing is saved into a collection"],
  "areas/import/ImportPage.tsx": [2, "the start of the import, which names it and asks; the file is the one to read"],
  "areas/lab/LabPage.tsx": [1, "a file to read"],
  "areas/sealed/TickDialog.tsx": [1, "stands in the window, and asks if it is gone"],
  "areas/settings/Backup.tsx": [1, "a backup"],
  "ui/DeleteCollection.tsx": [2, "about the collection it names"],
};

test("the check finds a form that saves into whatever is open", () => {
  expect(readsOpen("const { files, file = null } = useOpenCollection(); return <form />")).toBe(1);
  expect(readsOpen("const { library, open: { file } } = useOpenLibrary(); return <FormDialog />")).toBe(1);
  expect(readsOpen("run({ file: openNow(client) }); return <Dialog open />")).toBe(1);
  expect(readsOpen("const chosen = useOpenCollection(); run(chosen.file); return <form />")).toBe(1);
  expect(readsOpen("const { own } = useOpenCollection(); return <form />")).toBe(1);
  expect(readsOpen("const { library, open: opened } = useOpenLibrary(); run(opened.file); return <form />")).toBe(1);
  expect(readsOpen("const all = useOpenLibrary(); run(all.open.file); return <form />")).toBe(1);
  expect(readsOpen("const chosen = usePreferences(); run(chosen?.collection); return <form />")).toBe(1);
  expect(readsOpen("const { files } = useOpenCollection(); return <form />")).toBe(0);
  expect(readsOpen("const { file } = useOpenCollection(); return <Page />")).toBe(0);
  expect(isNotKept("path: { filename: file } … <form>")).toBe(1);
  expect(isNotKept("const { file } = useFormCollection(opened); path: { filename: file } … <form>")).toBe(0);
});

test("every form saves into the collection it was opened for", () => {
  const files = globSync("{areas,ui,app}/**/*.tsx", { cwd: src }).map((file) => file.replaceAll("\\", "/"));
  const found = files.flatMap((file) => {
    const code = readFileSync(resolve(src, file), "utf8");
    const count = readsOpen(code) + isNotKept(code);
    return count > 0 ? [[file, count]] : [];
  });
  expect(files.length).toBeGreaterThan(100);
  // Also fails if something is allowed that is not there any more.
  expect(Object.fromEntries(found)).toEqual(Object.fromEntries(Object.entries(ALLOWED).map(([file, [count]]) => [file, count])));
});
