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

/** Milliseconds after which the storage is asked once more while the earlier questions stay open; then it is let be. */
const AGAIN_MS = [3000, 6000, 12_000, 24_000];

/**
 * A question whose answer must not get lost. WebKit's storage may never answer the first one after the app is opened
 * anew, and a slow start may take long: so it is asked again, each time on a new connection, and the first answer counts.
 */
function insisting<Result>(ask: () => Promise<Result>): Promise<Result> {
  return new Promise((resolve, reject) => {
    let failed = 0;
    let timer: ReturnType<typeof setTimeout>;
    const put = (time: number) => {
      ask().then(
        (result) => {
          clearTimeout(timer);
          resolve(result);
        },
        (error: unknown) => {
          if (++failed > AGAIN_MS.length) reject(error instanceof Error ? error : new Error("Not read"));
        },
      );
      const wait = AGAIN_MS[time];
      if (wait !== undefined) timer = setTimeout(put, wait, time + 1);
    };
    put(0);
  });
}

/** The pictures that are not at the server yet, kept by the browser. Without a storage nothing is kept. */
export const keptPictures: Required<Keep> | undefined = typeof indexedDB === "undefined" ? undefined : {
  all: () => insisting(async () => {
    const stored = (await done((await store("readonly")).getAll())) as Stored[];
    return stored.map(({ id, bytes, meta, taken }): Kept => ({ id, meta, taken, picture: new Blob([bytes], { type: "image/jpeg" }) }));
  }),
  put: async ({ id, picture, meta, taken }) => {
    const bytes = await picture.arrayBuffer();
    await soon((async () => void (await done((await store("readwrite")).put({ id, bytes, meta, taken } satisfies Stored))))());
  },
  any: () => insisting(async () => (await done((await store("readonly")).count())) > 0),
  delete: (id) => soon((async () => void (await done((await store("readwrite")).delete(id))))()),
};
