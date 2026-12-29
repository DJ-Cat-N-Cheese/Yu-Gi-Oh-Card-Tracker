import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type RefObject, useCallback, useEffect, useEffectEvent, useRef, useState } from "react";

import { api, CLIENT_HEADERS, take } from "../../api/client";
import { ApiError, ConnectionError, messageOf } from "../../api/errors";
import { cardsOf, DEVICE, type Item, itemsQuery, sessionQuery, useScanNews } from "../../data/scan";
import { newKey } from "../../data/tries";
import { type Recording, useRecording } from "../../data/useRecording";
import { type Sharing, useSharing } from "../../data/useSharing";
import { closeMessage, isOpen, say } from "../../ui/say";
import { Capturer, type CaptureMeta, type CaptureState, type Heard, NOTHING_YET } from "./capture";
import { placeOfNewCard, useLeaving, useSettings } from "./data";
import { GUIDE, type Outline, type Point } from "./follow";
import { Frames, inCamera, onPlane, pictureOf, type Plane, planeOf } from "./frames";
import { cameraLine, type Doing, isSameAgain, lampHint, type Line } from "./line";
import { laying } from "./laying";
import { mayPass, outbox, send, setScanning } from "./sending";
import { signals } from "../../ui/signals";
import { aimCamera, type Camera, useCamera } from "../../ui/useCamera";

const EVERY_MS = 66;
const LIT_MS = 1500;
/** Set code, text and edition line of a card in its frame: light and focus are measured there. */
const SMALL_PRINT: Point = [(GUIDE[0][0] + GUIDE[1][0]) / 2, GUIDE[0][1] + 0.85 * (GUIDE[3][1] - GUIDE[0][1])];

const ask = (id: string): Promise<Heard> => take(api.GET("/api/v1/scan/captures/{capture_id}", { params: { path: { capture_id: id } } }));

/** One message for all cards that got no picture of use, until somebody closes it. */
let missed = { count: 0, message: -1 };
function sayMissed(): void {
  const count = isOpen(missed.message) ? missed.count + 1 : 1;
  closeMessage(missed.message);
  missed = { count, message: say(count === 1 ? "One card was not read. Lay it down again." : `${count} cards were not read. Lay them down again.`, { bad: true }) };
}

const ownName = (): string => (window.matchMedia("(pointer: coarse)").matches ? "Another phone or tablet" : "Another computer");

export interface Scanner {
  camera: Camera;
  line: Line;
  /** The card that was read last, for as long as it is news. */
  latest: Item | undefined;
  /** Said while a lamp mirrors on the card and hides its edition. */
  hint: string | undefined;
  /** A card lies there that is not in the list yet, so "One more" would add the card before it. */
  unknown: boolean;
  /** Changes with every card, so that its frame lights up once. */
  flash: { kind: "seen" | "good" | "question"; id: number } | undefined;
  plane: Plane | undefined;
  /** Where the followed card is now; told many times a second, so not through React. */
  onOutline: (listener: (outline: Outline) => void) => () => void;
  start: (device?: string) => Promise<void>;
  takePicture: () => void;
  sendFiles: (files: readonly File[]) => Promise<void>;
  sendingFiles: boolean;
  act: (doing: Doing) => void;
  pause: (paused: boolean) => void;
  /** A line turned out to be the card of this other line, which lights up. */
  joined: { id: string; at: number } | undefined;
  /** This card is to be taken once more: also the one that still lies there. */
  again: (item: Item) => void;
  recording: Recording;
  sharing: Sharing;
}

/** Camera, pictures, server and signals together. */
export function useScanner(video: RefObject<HTMLVideoElement | null>, onOneMore: (item: Item & { again?: string | null }) => void): Scanner {
  const client = useQueryClient();
  const camera = useCamera(video);
  const { data: session } = useQuery(sessionQuery);
  const { data: items } = useQuery(itemsQuery);
  const change = useSettings();
  const [capture, setCapture] = useState<CaptureState>(NOTHING_YET);
  const recording = useRecording(video, session?.settings.rotation ?? 0);
  const sharing = useSharing(video, session?.settings.rotation ?? 0, camera.status === "on");
  const { mark } = recording;
  const [capturer] = useState(() => new Capturer({
    mark,
    isRead: () => client.getQueryData(sessionQuery.queryKey)?.settings.reading_paused !== true,
    outbox, ask, mayPass, place: () => placeOfNewCard(client), newId: newKey, device: DEVICE, onChange: setCapture,
    onTaken: (placement, picture) => {
      laying.add(placement, picture);
      signals.give("recognised");
    },
    onMissed: () => {
      sayMissed();
      signals.give("unreadable");
    },
  }));
  const [problem, setProblem] = useState<{ reason: string; placement: number }>();
  const [latestId, setLatestId] = useState<string>();
  const [againId, setAgainId] = useState<string>(); // the line that says "seen again" since a moment
  const [unknown, setUnknown] = useState(false);
  const [joined, setJoined] = useState<Scanner["joined"]>();
  const [flash, setFlash] = useState<Scanner["flash"]>();
  const [plane, setPlane] = useState<Plane>();
  const [sendingFiles, setSendingFiles] = useState(false);
  const outlines = useRef(new Set<(outline: Outline) => void>());
  // What is news: everything that was not there when the page opened. The list itself may be faster than the news.
  const [told] = useState(() => new Map(items?.map(({ id, state }) => [id, state as string])));
  const warned = useRef(-1);
  const lost = useRef(false); // the card that lies there cannot be read

  const settings = session?.settings;
  const rotation = settings?.rotation ?? 0;
  const running = camera.status === "on";
  const elsewhere = session?.camera ? !session.camera.this_device : false;
  const paused = settings?.paused ?? false;
  const looking = running && !elsewhere && !paused;

  useEffect(() => {
    setScanning(looking);
    return () => setScanning(false);
  }, [looking]);

  const light = useCallback((kind: "seen" | "good" | "question") => setFlash((old) => ({ kind, id: (old?.id ?? 0) + 1 })), []);

  useScanNews(({ type, data }) => {
    const news = data as Partial<Heard> & { id?: string; state?: string; reason?: string | null; accepted?: boolean; unread?: boolean; item_id?: string | null; into?: string };
    if (type === "capture.done" || (type === "capture.failed" && news.unread)) {
      const isThis = capturer.isOfThis(news.capture_id!);
      capturer.heard({
        capture_id: news.capture_id!, state: type === "capture.done" ? "done" : "unread", more: news.more ?? false, after: news.after ?? 0,
        accepted: news.accepted ?? true, reason: news.reason ?? null, item_id: news.item_id ?? null, lamp: news.lamp ?? false,
      });
      if (!isThis) return; // about a card that is gone: if it got lost, that is said
      if (news.item_id || news.reason === "no_card") setUnknown(false);
      const reason = type === "capture.failed" ? "not_read" : news.accepted === false ? (news.reason ?? undefined) : undefined;
      setProblem(reason ? { reason, placement: capture.placement } : undefined);
      lost.current = reason !== undefined && !news.more;
      if (reason && !news.more && running && warned.current !== capture.placement) {
        warned.current = capture.placement; // once for each card
        signals.give("unreadable");
      }
    }
    if (type === "item.removed" && news.into) setJoined({ id: news.into, at: Date.now() });
    if (type === "item.changed" && news.id && news.state) tell(news.id, news.state);
  });

  function tell(id: string, state: string): void {
    const before = told.get(id);
    told.set(id, state);
    if (before === state || (before && before !== "reading") || !["ready", "saved", "needs_review", "reading"].includes(state)) return;
    setLatestId(id);
    if (state === "reading" || !looking) return;
    light(state !== "needs_review" ? "good" : "question");
    // Its picture was heard already. A second sound only asks for something about the card that still lies there.
    if (state === "needs_review" && id === capture.item) signals.give("question");
  }

  // A card that only got the mark "seen again" is news too: no new line shows it, and its own may be far up.
  const marks = useRef<Map<string, string | null>>(undefined);
  const noteAgain = useEffectEvent((list: readonly Item[]) => {
    const before = marks.current;
    marks.current = new Map(list.map(({ id, seen_again: said }) => [id, said]));
    const marked = before && list.find(({ id, seen_again: said }) => said !== null && said !== before.get(id));
    if (!marked || !looking) return;
    setLatestId(marked.id);
    setAgainId(marked.id);
    light("seen");
  });
  useEffect(() => {
    if (items) noteAgain(items);
  }, [items]);

  // A card is news for a moment; one that is still being read, until it is read.
  const latest = items?.find(({ id }) => id === latestId);
  const shownMs = settings?.result_ms ?? 2500;
  const seenAgain = latest !== undefined && latest.id === againId && latest.seen_again !== null;
  const settled = latest && latest.state !== "reading" && !isSameAgain(latest) && !seenAgain;
  useEffect(() => {
    if (!settled) return;
    const timer = setTimeout(() => setLatestId((id) => (id === latestId ? undefined : id)), shownMs);
    return () => clearTimeout(timer);
  }, [latestId, settled, shownMs]);

  useEffect(() => {
    if (!joined) return;
    const timer = setTimeout(() => setJoined(undefined), LIT_MS);
    return () => clearTimeout(timer);
  }, [joined]);

  useEffect(() => {
    if (!settings) return;
    signals.allow(settings.sound, settings.vibration);
    capturer.setUp(settings.hands_free, settings.rotation);
  }, [capturer, settings]);
  useEffect(() => {
    if (looking) capturer.resume();
  }, [capturer, looking]);
  useEffect(() => () => signals.stop(), []);
  useEffect(() => capturer.open(), [capturer]);

  const look = useEffectEvent((frames: Frames) => {
    const element = video.current;
    if (!element || element.readyState < 2 || element.videoWidth === 0) return;
    const now = planeOf(element.videoWidth, element.videoHeight, rotation);
    if (now.width !== plane?.width || now.height !== plane.height) setPlane(now);
    const { isNew, gone, outline } = capturer.look(frames.view(now, rotation), performance.now() / 1000);
    outlines.current.forEach((listener) => listener(outline));
    if (isNew) lost.current = false;
    if (lost.current) setUnknown(!gone); // taken away, it stands in the way of "One more" no longer
    if (isNew) {
      if (!outbox.full) light("seen");
      setProblem(undefined);
      setLatestId(undefined); // what was read before says nothing about this one
      setAgainId(undefined);
      setUnknown(true);
    }
  });
  useEffect(() => {
    if (!looking || !video.current) return;
    const frames = new Frames(video.current);
    const timer = setInterval(() => look(frames), EVERY_MS);
    return () => clearInterval(timer);
  }, [looking, video]);

  const { device: opened } = camera;
  useEffect(() => {
    if (running && opened !== undefined && plane && video.current) void aimCamera(video.current, ...inCamera(plane, rotation, onPlane(plane, SMALL_PRINT)));
  }, [opened, plane, rotation, running, video]);

  const holdCamera = useCallback(async (takeOver: boolean) => {
    try {
      await take(api.POST("/api/v1/scan/session/camera", { body: { device_id: DEVICE, name: ownName(), take_over: takeOver } }));
    } catch (error) {
      // Another device is scanning: the line on the picture says so and offers to take over.
      if (!(error instanceof ApiError && error.code === "camera_in_use")) say(`The camera is on, but the server does not answer. ${messageOf(error)}`, { bad: true });
    }
    await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  }, [client]);

  useLeaving(() => {
    if (camera.status === "off") return;
    void fetch(`/api/v1/scan/session/camera?device_id=${DEVICE}`, { method: "DELETE", keepalive: true, headers: CLIENT_HEADERS }).catch(() => undefined);
  });

  const start = async (device?: string) => {
    signals.start(); // in the tap, or browsers allow no sound
    capturer.restart();
    if (await camera.start(device)) await holdCamera(false);
  };
  const pause = (next: boolean) => change({ paused: next });

  const sendFiles = async (files: readonly File[]) => {
    signals.start();
    setSendingFiles(true);
    const place = await placeOfNewCard(client);
    let sent = 0;
    let trouble: string | undefined;
    const refused: File[] = [];
    let because: "paused" | "other_camera" | undefined;
    for (const [number, file] of files.entries()) {
      try {
        const picture = await pictureOf(file);
        const capture_id = newKey();
        const meta: CaptureMeta = { capture_id, device_id: DEVICE, sequence: number, trigger: "file", placement: `file.${capture_id}`, rotation: 0, ...(place && { place }) };
        const reason = await sendUntilTaken(picture, meta);
        if (!reason) sent++;
        else {
          refused.push(file);
          because = reason;
          trouble = reason === "paused" ? "The scanner is paused." : "Another device is scanning.";
        }
      } catch (error) {
        trouble = error instanceof ApiError || error instanceof ConnectionError ? messageOf(error) : "This browser cannot open the file as a picture.";
      }
    }
    setSendingFiles(false);
    // Also without a live camera there is a way on: go on, or take over, and then send the refused ones.
    const again = async () => {
      if (because === "other_camera") await holdCamera(true);
      else await take(api.PATCH("/api/v1/scan/session", { body: { paused: false } })).catch(() => undefined); // still paused: it says so again
      await sendFiles(refused);
    };
    if (trouble) say(`${sent} of ${files.length} pictures sent. ${trouble}`, { bad: true, ...(because && { action: { label: because === "paused" ? "Go on and send" : "Scan here", run: () => void again() } }) });
    else say(files.length === 1 ? "Picture sent, reading" : `${cardsOf(sent).replace("card", "picture")} sent, reading`);
  };

  const line = cameraLine({ camera: camera.status, capture, session, problem: problem?.placement === capture.placement ? problem.reason : undefined, latest, seenAgain });
  return {
    recording, sharing, camera, line, latest, hint: looking ? lampHint(capture, items) : undefined, unknown: unknown && looking, joined, flash, plane, start, pause, sendFiles, sendingFiles,
    takePicture: () => capturer.press(),
    again: (item) => {
      if (looking && item.id === capture.item) capturer.restart();
      else say("Lay the card down once more");
    },
    onOutline: useCallback((listener) => {
      outlines.current.add(listener);
      return () => void outlines.current.delete(listener);
    }, []),
    act: (doing) => {
      if (doing === "retry") void start();
      if (doing === "takeOver") void holdCamera(true);
      if (doing === "resume") pause(false);
      if (doing === "read") change({ reading_paused: false });
      if (doing === "oneMore" && latest) onOneMore(seenAgain ? { ...latest, again: latest.seen_again } : latest);
    },
  };
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** The reason if it was refused and will not be read. A full queue is waited for; a broken connection is tried five times. */
async function sendUntilTaken(picture: Blob, meta: CaptureMeta): Promise<"paused" | "other_camera" | undefined> {
  for (let failures = 0; ; ) {
    try {
      const { accepted, reason } = await send(picture, meta);
      if (accepted) return undefined;
      if (reason === "paused" || reason === "other_camera") return reason;
    } catch (error) {
      if (!mayPass(error) || ++failures >= 5) throw error;
    }
    await wait(1000);
  }
}
