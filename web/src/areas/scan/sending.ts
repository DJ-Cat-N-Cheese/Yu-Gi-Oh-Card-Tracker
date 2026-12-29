import { useEffect, useState, useSyncExternalStore } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { collectionIsSaved } from "../../data/preferences";
import { counted } from "../../ui/Figures";
import { say } from "../../ui/say";
import type { CaptureMeta } from "./capture";
import { keptPictures } from "./keptPictures";
import { laying } from "./laying";
import { Outbox } from "./outbox";

/** Whether this tab scans at this moment. Otherwise a late picture does not take the camera again. */
let isScanning = false;
export const setScanning = (scanning: boolean): void => void (isScanning = scanning);

export async function send(picture: Blob, meta: CaptureMeta) {
  await collectionIsSaved();
  const form = new FormData();
  form.append("frame", picture, "frame.jpg");
  form.append("meta", JSON.stringify({ ...meta, ...(meta.camera && isScanning && { camera: "holds" }) }));
  return take(api.POST("/api/v1/scan/captures", { body: form as unknown as { frame: string; meta: string } })); // the client sends a form as it is
}
/** Refused for good are only pictures the server cannot use; everything else passes. */
export const mayPass = (error: unknown): boolean => !(error instanceof ApiError) || error.status >= 500 || error.status === 401 || error.status === 429;

/** Of this tab, also while another page is open: what was laid down is sent. */
export const outbox = new Outbox({
  send, mayPass, onAnswer: ({ placement, capture_id: id }, item) => laying.became(placement ?? id, item),
  after: (seconds, run) => void setTimeout(run, seconds * 1000),
  keep: keptPictures,
  // Its line stands again until the server has it, as before the page was loaded again.
  onKept: (picture, { card, placement, capture_id: id }) => {
    const key = placement ?? id;
    if (card && !laying.now().some((one) => one.key === key)) laying.add(key, Promise.resolve(picture));
  },
  onTooOld: (count) => say(`${counted(count, "picture")} from more than a day ago not sent. Scan those cards again.`, { bad: true }),
  onKeptRefused: () => say("A picture from before was not accepted. Scan that card again.", { bad: true }),
});
if (typeof window !== "undefined") {
  window.addEventListener("beforeunload", (event) => {
    if (outbox.count > 0) event.preventDefault();
  });
}

const subscribe = (watcher: () => void) => outbox.watch(watcher);
const LONG_MS = 1000;
/** How many pictures still have to be sent, if that takes longer than it should. */
export function useLateWaiting(): number {
  const count = useSyncExternalStore(subscribe, () => outbox.count);
  const [isLate, setIsLate] = useState(false);
  const some = count > 0;
  useEffect(() => {
    if (!some) return;
    const timer = setTimeout(() => setIsLate(true), LONG_MS);
    return () => {
      clearTimeout(timer);
      setIsLate(false);
    };
  }, [some]);
  return isLate ? count : 0;
}
