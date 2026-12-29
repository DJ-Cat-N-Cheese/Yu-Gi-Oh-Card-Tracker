import { queryOptions } from "@tanstack/react-query";

import { api, CLIENT_HEADERS, take } from "../../api/client";
import { reportConnectionLost } from "../../api/connection";
import { dataHeader } from "../../api/dataName";
import { ApiError, ConnectionError } from "../../api/errors";
import type { components } from "../../api/schema";
import type { Once } from "../../data/change";
import { dayNumber, longDate, today } from "../../data/money";

type Schemas = components["schemas"];
export type Settings = Schemas["SettingsResponse"];
export type Key = Schemas["ApiKeyInfo"];
export type Scope = Schemas["ApiKeyCreateRequest"]["scope"];
export type Checked = Schemas["CheckedBackup"];
export type Waiting = Schemas["WaitingRestore"];
export type Kept = Schemas["KeptData"];
export type Mode = Checked["mode"];

export const settingsQuery = queryOptions({
  queryKey: ["settings", "app"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/settings", { signal })),
});
export const keysQuery = queryOptions({
  queryKey: ["keys"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/keys", { signal })),
});
export const devicesQuery = queryOptions({
  queryKey: ["settings", "devices"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/session/devices", { signal })),
});
export const madeQuery = queryOptions({
  queryKey: ["jobs", "backup", "made"], // loaded again when a job has ended
  queryFn: ({ signal }) => take(api.GET("/api/v1/backup/automatic", { signal })),
});

export const restoredQuery = queryOptions({
  queryKey: ["settings", "restored"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/backup/restored", { signal })),
});

/** The data from before each restore. Nothing deletes it by itself. */
export const keptQuery = queryOptions({
  queryKey: ["settings", "kept"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/backup/kept", { signal }))).folders,
});

/** Said before a backup is made: the photos of scanned cards that wait for a look are private, and in it. */
export const photosQuery = queryOptions({
  queryKey: ["settings", "backup-photos"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/backup/check", { params: { query: { images: false } }, signal })),
});

const localDay = (iso: string): string => {
  const time = new Date(iso);
  return `${time.getFullYear()}-${String(time.getMonth() + 1).padStart(2, "0")}-${String(time.getDate()).padStart(2, "0")}`;
};
/** `today`, `yesterday`, or `4 May 2026` */
export function dayWords(iso: string): string {
  const ago = dayNumber(today()) - dayNumber(localDay(iso));
  return ago === 0 ? "today" : ago === 1 ? "yesterday" : longDate(localDay(iso));
}

export const SCOPES: Record<Scope, { label: string; detail: string }> = {
  suggest: { label: "Read and suggest", detail: "Look at decks and cards and propose decks, change nothing" },
  read: { label: "Read", detail: "Look at everything, change nothing" },
  write: { label: "Read and change", detail: "Also change collections and decks" },
  admin: { label: "Admin", detail: "Also delete, change the card catalog, settings, backups and keys" },
};

/** `Read and change, used today, ends 1 March 2027` */
export function keyWords({ scope, created_at, last_used_at, expires_at, revoked_at, status }: Key): string {
  return [
    SCOPES[scope as Scope]?.label ?? scope,
    last_used_at ? `used ${dayWords(last_used_at)}` : `created ${dayWords(created_at)}, not used yet`,
    status === "revoked" && revoked_at ? `revoked ${dayWords(revoked_at)}` : expires_at && `${status === "expired" ? "ended" : "ends"} ${dayWords(expires_at)}`,
  ].filter(Boolean).join(", ");
}

const COUNTS: [string, string][] = [
  ["collections", "Collections"], ["collection_quantity", "Copies"], ["decks", "Decks"], ["ledger_operations", "Purchases and sales"], ["storage_images", "Pictures of storages"],
  ["card_databases", "Card databases"], ["price_files", "Price files"], ["audit_entries", "History entries"], ["legacy_changelog_lines", "Lines of old change logs"], ["card_images", "Card pictures"],
];
/** What a backup has, beside what is here now. What neither has is left out. */
export const countsOf = ({ bundle_counts: there, current_counts: here }: Checked): { label: string; there: number; here: number }[] =>
  COUNTS.map(([key, label]) => ({ label, there: there[key] ?? 0, here: here[key] ?? 0 })).filter((one) => one.there > 0 || one.here > 0);

const files = (folders: Record<string, number> | undefined): string => Object.values(folders ?? {}).reduce((all, count) => all + count, 0).toLocaleString("en-US");
/** What each way of restoring does to the files. The check was made for `replace`, which knows both. */
export function effectOf({ added, changed, removed }: Checked, mode: Mode): string {
  return mode === "merge"
    ? `Adds ${files(added)} files. ${files(changed)} that differ stay as they are here.`
    : `Adds ${files(added)} files, changes ${files(changed)}, removes ${files(removed)}.`;
}

/** Sends a backup. The browser reads it in parts from the disk; `fetch` could not say how far it is. */
export function sendBackup<Answer extends Checked | Waiting>(file: File, mode: Mode, isCheck: boolean, onProgress: (sent: number) => void, once?: Once): Promise<Answer> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `/api/v1/backup/restore?${new URLSearchParams({ mode, dry_run: String(isCheck) })}`);
    for (const [name, value] of Object.entries({ ...CLIENT_HEADERS, ...dataHeader(), ...once, "Content-Type": "application/zip" })) request.setRequestHeader(name, value);
    request.upload.addEventListener("progress", ({ loaded }) => onProgress(Math.min(1, loaded / file.size)));
    const lost = () => {
      reportConnectionLost();
      reject(new ConnectionError());
    };
    request.addEventListener("error", lost);
    request.addEventListener("abort", lost);
    request.addEventListener("load", () => {
      let body: unknown;
      try {
        body = JSON.parse(request.responseText);
      } catch {} // a page of a server in between
      if (request.status >= 200 && request.status < 300 && body) return resolve(body as Answer);
      const headers = new Headers();
      for (const name of ["Idempotency-Replayed", "X-OpenYuGi-Nothing-Saved", "Retry-After"]) {
        const value = request.getResponseHeader(name);
        if (value !== null) headers.set(name, value);
      }
      reject(new ApiError(request.status, typeof body === "object" && body !== null ? body : undefined, headers));
    });
    request.send(file);
  });
}

export type MemoryStatus = Schemas["MemoryStatus"];
export type MemoryMode = MemoryStatus["mode"];
export const memoryQuery = queryOptions({
  queryKey: ["settings", "memory"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/settings/memory", { signal })),
  refetchInterval: 15_000, // which expensive jobs run changes by itself
});

/** `4,096 MB memory, 2 CPUs`, or `no limit found` */
export function limitWords({ memory_limit_mb: memory, cpus }: MemoryStatus): string {
  const cores = `${cpus.toLocaleString("en-US")} ${cpus === 1 ? "CPU" : "CPUs"}`;
  return memory ? `${memory.toLocaleString("en-US")} MB memory, ${cores}` : `no memory limit found, ${cores}`;
}
