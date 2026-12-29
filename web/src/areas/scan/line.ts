import type { Item, ScanSession } from "../../data/scan";
import type { CaptureState } from "./capture";
import type { CameraStatus } from "../../ui/useCamera";

export type Doing = "retry" | "takeOver" | "oneMore" | "resume" | "read";

/** The one line on the picture. It says what to do, or what the app is doing. */
export interface Line {
  tone: "good" | "warn" | "bad";
  text: string;
  action?: { label: string; does: Doing };
}

export interface Situation {
  camera: CameraStatus;
  capture: CaptureState;
  session: Pick<ScanSession, "engine" | "camera" | "counts" | "settings"> | undefined;
  /** Why the last picture was of no use, as long as the same card lies there. */
  problem: string | undefined;
  /** The card that was just read; undefined after a moment. */
  latest: Pick<Item, "state" | "question" | "name" | "open" | "set_code"> | undefined;
  /** It was seen once more just now, and got no line of its own for that. */
  seenAgain?: boolean;
}

const PROBLEMS: Record<string, string> = {
  blurry: "Hold still",
  no_card: "No card found, place it in the frame",
  unsure: "Hold still",
  not_read: "Not readable, take another picture",
};
const GOT_IT = "Got it, next card";
/** What is not known yet, in the words of a person. */
const MISSING: Record<string, string> = {
  card: "which card it is", printing: "the set code", rarity: "the rarity", artwork: "the artwork", language: "the language", edition: "the edition", product: "the product",
};
/** Not all of it: the first two say enough, and the line stays short. */
export function missingOf({ open, question }: Pick<Item, "open" | "question">): string {
  const parts = open.length > 0 ? open : [question ?? "card"];
  return parts.includes("card") ? MISSING.card! : parts.slice(0, 2).map((part) => MISSING[part] ?? part).join(" and ");
}

/** Everything about the card is clear; only a person knows whether it is one more copy. */
export const isSameAgain = ({ state, question, open }: Pick<Item, "state" | "question" | "open">): boolean =>
  state === "needs_review" && question === "possible_copy" && open.length === 0;

export function cameraLine({ camera, capture, session, problem, latest, seenAgain }: Situation): Line {
  if (camera === "blocked") return { tone: "bad", text: "The browser blocks the camera", action: { label: "Try again", does: "retry" } };
  if (camera === "unavailable") return { tone: "bad", text: "Live camera unavailable at this address", action: { label: "Try again", does: "retry" } };
  if (camera === "none") return { tone: "bad", text: "No camera found", action: { label: "Try again", does: "retry" } };
  if (camera === "gone") return { tone: "bad", text: "Camera gone", action: { label: "Try again", does: "retry" } };
  if (camera === "starting" || !session) return { tone: "warn", text: "Starting the camera" };
  const late = capture.waiting > 0 ? `, ${capture.waiting} ${capture.waiting === 1 ? "picture" : "pictures"} to send` : "";
  if (session.camera && !session.camera.this_device) {
    return { tone: "warn", text: `${session.camera.name} is scanning${late}`, action: { label: "Scan here", does: "takeOver" } };
  }
  // Only now would the picture of the next card be lost.
  if (capture.full) return { tone: "bad", text: `Wait, ${capture.waiting} pictures to send` };
  if (capture.stuck === "connection") return { tone: "bad", text: capture.waiting > 1 ? `Connection lost, ${capture.waiting} pictures wait` : "Connection lost, trying again" };
  if (capture.stuck === "refused") return { tone: "bad", text: "The pictures are refused. Load this page again." };
  if (session.settings.paused) return { tone: "warn", text: `Paused${late}`, action: { label: "Go on", does: "resume" } };
  const waiting = session.counts.waiting_pictures;
  if (session.settings.reading_paused) {
    return { tone: "warn", text: `Reading is paused${waiting > 0 ? `, ${waiting} ${waiting === 1 ? "picture waits" : "pictures wait"}` : ""}`, action: { label: "Read them", does: "read" } };
  }
  if (session.engine.status === "unavailable" || capture.stuck === "scanner_unavailable") {
    return { tone: "bad", text: session.engine.message ?? "The scanner does not work right now. Pictures wait." };
  }
  if (session.engine.status === "starting") return { tone: "warn", text: "The scanner is starting" };
  if (problem) return { tone: "warn", text: PROBLEMS[problem] ?? "Hold still" };
  // Its mark stands in its line, which may be far up in the list.
  if (latest && seenAgain) return { tone: "warn", text: `Seen again: ${latest.name ?? "card"}. Next card`, action: { label: "One more", does: "oneMore" } };
  if (latest?.state === "needs_review") {
    if (isSameAgain(latest)) return { tone: "warn", text: "Same card again, or one more?", action: { label: "Yes, one more", does: "oneMore" } };
    if (latest.question === "possible_copy") return { tone: "warn", text: "Same card again, or one more? Answer in the list" };
    return { tone: "good", text: latest.name === null ? "Got it, but not recognized. Next card" : `${GOT_IT}. Open: ${missingOf(latest)}` };
  }
  if (latest?.state === "ready" || latest?.state === "saved") return { tone: "good", text: `Got it: ${latest.name ?? "card"}` };
  if (capture.placement > 0 && capture.reading && !capture.taken) return { tone: "good", text: "Hold still" };
  if (capture.taken && capture.waiting && !capture.stuck) return { tone: "good", text: "Sending, keep this tab open. Next card" };
  return { tone: "good", text: capture.taken ? GOT_IT : capture.placement > 0 ? "Place the next card" : "Ready, place a card" };
}

/** One sentence, only as long as the lamp is seen on the card and nobody has answered its edition. */
export function lampHint({ lamp }: CaptureState, items: readonly Item[] | undefined): string | undefined {
  const item = items?.find(({ id }) => id === lamp);
  return lamp === undefined || (item && !item.open.includes("edition")) ? undefined : "Move the lamp to the side: the edition cannot be read";
}
