/**
 * The first part of every query key. A change names the areas it touches, and every query in them is loaded
 * again; so a key that starts with anything else does not compile.
 */
export type QueryArea = "app" | "collections" | "decks" | "purchases" | "sealed" | "scan" | "review" | "imports" | "jobs" | "keys" | "settings" | "updates" | "images" | "preferences";

/** `content`: loaded under its version, so it never changes. */
type KeyStart = QueryArea | "history" | "session" | "content";

declare module "@tanstack/react-query" {
  interface Register {
    queryKey: readonly [KeyStart, ...unknown[]];
  }
}

export const collectionKey = (file: string) => ["collections", file, "compact"] as const;
