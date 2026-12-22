import { useSyncExternalStore } from "react";

/** A card that was laid down and is not in the session yet: its picture is on the way to the server. */
export interface Laying {
  /** The name of its placement. Its line keeps this key when the session has the card. */
  key: string;
  at: string;
  picture: string | undefined;
  /** What the server called it. Its card is about to come into the list. */
  item?: string;
}

const LONGEST_MS = 10_000;
const KEPT = 600; // more than a session has lines in view

/** Lives as long as the tab, like the pictures that wait to be sent. */
class Layings {
  private list: readonly Laying[] = [];
  /** Which card of the session a placement became. */
  private readonly keys = new Map<string, string>();
  /** The how manyth card of this tab a placement was. Kept, so that a later card that is known sooner stays above it. */
  private readonly places = new Map<string, number>();
  private count = 0;
  private readonly watchers = new Set<() => void>();

  add(key: string, picture: Promise<Blob>): void {
    this.places.set(key, ++this.count);
    if (this.places.size > KEPT) this.places.delete(this.places.keys().next().value!);
    this.set([...this.list, { key, at: new Date().toISOString(), picture: undefined }]);
    picture.then((blob) => {
      if (!this.list.some((one) => one.key === key)) return;
      const address = URL.createObjectURL(blob);
      this.set(this.list.map((one) => (one.key === key ? { ...one, picture: address } : one)));
    }, () => this.gone(key));
  }

  /** The server has its picture. `item`: the line it got there; without one there was no card. */
  became(key: string, item: string | undefined): void {
    if (!this.list.some((one) => one.key === key && !one.item)) return; // a later picture of a card that has its line
    if (!item) return this.gone(key);
    this.keys.set(item, key);
    if (this.keys.size > KEPT) this.keys.delete(this.keys.keys().next().value!);
    this.set(this.list.map((one) => (one.key === key ? { ...one, item } : one)));
    setTimeout(() => this.gone(key), LONGEST_MS); // it left the session again before the page saw it
  }

  /** The key of a line, the same before and after the server knew the card. */
  keyOf(item: string): string {
    return this.keys.get(item) ?? item;
  }

  /** When it was laid down, among the cards of this tab. Nothing is known about those of other devices. */
  placeOf(key: string): number | undefined {
    return this.places.get(key);
  }

  gone(key: string): void {
    const one = this.list.find((other) => other.key === key);
    if (!one) return;
    if (one.picture) URL.revokeObjectURL(one.picture);
    this.set(this.list.filter((other) => other !== one));
  }

  readonly now = (): readonly Laying[] => this.list;
  readonly watch = (watcher: () => void): (() => void) => {
    this.watchers.add(watcher);
    return () => void this.watchers.delete(watcher);
  };
  private set(list: readonly Laying[]): void {
    this.list = list;
    this.watchers.forEach((watcher) => watcher());
  }
}
export const laying = new Layings();
export const useLaying = (): readonly Laying[] => useSyncExternalStore(laying.watch, laying.now);
