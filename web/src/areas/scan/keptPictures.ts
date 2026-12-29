import type { CaptureMeta } from "./capture";
import type { Keep, Kept } from "./outbox";

const NAME = "openyugi-scan";
const STORE = "waiting-pictures";
/** A browser whose storage does not answer must not hold up the scanning. */
const LONGEST_MS = 2000;

/** As bytes: WebKit refuses to store a `Blob` in a private window. */
interface Stored {
  id: string;
  bytes: ArrayBuffer;
  meta: CaptureMeta;
  taken: number;
}

function done<Result>(request: IDBRequest<Result>): Promise<Result> {
  return new Promise((resolve, reject) => {
    request.addEventListener("success", () => resolve(request.result));
    request.addEventListener("error", () => reject(request.error ?? new Error("Not kept")));
  });
}

async function store(mode: IDBTransactionMode): Promise<IDBObjectStore> {
  const opening = indexedDB.open(NAME, 1);
  opening.addEventListener("upgradeneeded", () => void opening.result.createObjectStore(STORE, { keyPath: "id" }));
  const database = await done(opening);
  const transaction = database.transaction(STORE, mode);
  database.close(); // happens when the transaction is over
  return transaction.objectStore(STORE);
}

const soon = <Result>(work: Promise<Result>): Promise<Result> =>
  Promise.race([work, new Promise<never>((_, reject) => setTimeout(() => reject(new Error("The browser's storage does not answer")), LONGEST_MS))]);

/** The pictures that are not at the server yet, kept by the browser. Without a storage nothing is kept. */
export const keptPictures: Required<Keep> | undefined = typeof indexedDB === "undefined" ? undefined : {
  // Reading takes as long as it takes: a slow start of the app must not leave the pictures lying.
  all: async () => {
    const stored = (await done((await store("readonly")).getAll())) as Stored[];
    return stored.map(({ id, bytes, meta, taken }): Kept => ({ id, meta, taken, picture: new Blob([bytes], { type: "image/jpeg" }) }));
  },
  put: async ({ id, picture, meta, taken }) => {
    const bytes = await picture.arrayBuffer();
    await soon((async () => void (await done((await store("readwrite")).put({ id, bytes, meta, taken } satisfies Stored))))());
  },
  any: async () => (await done((await store("readonly")).count())) > 0,
  delete: (id) => soon((async () => void (await done((await store("readwrite")).delete(id))))()),
};
