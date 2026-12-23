import "./PictureWindow.css";

import { createContext, type CSSProperties, type MouseEvent, type PointerEvent, type ReactNode, type SyntheticEvent, useContext, useEffect, useEffectEvent, useRef, useState } from "react";

import { Dialog } from "./Dialog";
import { Icon } from "./Icon";
import { Segmented } from "./Segmented";
import { movedBy, nearTo, type Place, PRESSED, type View, WHOLE, zoomAt } from "./zoom";

export interface LargeImage {
  /** Says in a word or two which one it is. */
  name: string;
  alt: string;
  address: string;
  /** Shown until the large one is there, and if it never comes. */
  small?: string | undefined;
  /** Not the shape of a card, for example a whole camera picture. */
  otherShape?: boolean;
}

interface PictureWindowProps {
  title: string;
  pictures: readonly LargeImage[];
  /** The one that was pressed; undefined: closed. */
  at: number | undefined;
  onClose: () => void;
}

const CARD = 59 / 86;
const STEP = 1.5;
/** Which way the picture goes, so that one looks in the direction of the key. */
const ARROWS: Record<string, readonly [number, number]> = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
const ARROW_STEP = 0.25;
const PRESS_PX = 6; // a finger is never quite still

/**
 * A picture as large as the window allows, all of it at first. A press goes near to that place and the next one back;
 * then it is moved with the hand. Several pictures keep the place, so a line of one can be compared with the other.
 */
export function PictureWindow({ title, pictures, at, onClose }: PictureWindowProps) {
  return <Dialog open={at !== undefined} onClose={onClose} title={title} wide="picture"><Stage pictures={pictures} start={at ?? 0} onClose={onClose} /></Dialog>;
}

type Shown = Pick<PictureWindowProps, "title" | "pictures" | "at">;
const Show = createContext<(shown: Shown) => void>(() => undefined);

/** Around content that is made anew while it loads: a picture opened from it stays open. */
export function PictureHost({ children }: { children: ReactNode }) {
  const [shown, setShown] = useState<Shown>({ title: "", pictures: [], at: undefined });
  return <Show value={setShown}>{children}<PictureWindow {...shown} onClose={() => setShown({ ...shown, at: undefined })} /></Show>;
}
/** Opens the picture called `name` in the `PictureHost` around. */
export function useShowPicture(title: string, pictures: readonly LargeImage[]) {
  const show = useContext(Show);
  return (name: string) => () => show({ title, pictures, at: pictures.findIndex((one) => one.name === name) });
}

/** A small picture that opens the window. The magnifier in its corner says so, also where there is no pointer. */
export function PictureButton({ name, onOpen, children }: { name: string; onOpen: () => void; children: ReactNode }) {
  return <button type="button" className="picture-open" aria-label={`${name}, large`} aria-haspopup="dialog" onClick={onOpen}>{children}<span className="picture-sign"><Icon name="M11 18a7 7 0 100-14 7 7 0 000 14zM20 20l-4-4M11 8.5v5M8.5 11h5" /></span></button>;
}

const stay = (event: SyntheticEvent) => event.stopPropagation(); // the sheet under this window would be dragged along

function Stage({ pictures, start, onClose }: { pictures: readonly LargeImage[]; start: number; onClose: () => void }) {
  const [chosen, setChosen] = useState(start);
  const index = Math.min(chosen, pictures.length - 1);
  const [view, setView] = useState(WHOLE);
  const [held, setHeld] = useState(false); // follows the hand at once instead of gliding
  const [shapes, setShapes] = useState<Record<string, number>>({});
  const stage = useRef<HTMLDivElement>(null);
  const whole = useRef<HTMLButtonElement>(null);
  const fingers = useRef(new Map<number, { x: number; y: number }>());
  const wasMoved = useRef(false);
  const byFinger = useRef(false);
  const picture = pictures[index];
  const isLarge = view.scale > 1;

  const placeOf = (x: number, y: number): Place => {
    const box = whole.current!.getBoundingClientRect();
    return { x: (x - box.left) / box.width - 0.5, y: (y - box.top) / box.height - 0.5 };
  };
  const change = (isHeld: boolean, next: (view: View) => View) => {
    setHeld(isHeld);
    setView(next);
  };

  const press = (event: MouseEvent) => {
    if (event.detail > 0 && wasMoved.current) return;
    // Enter and Space have no place.
    const place = event.detail === 0 ? { x: 0, y: 0 } : placeOf(event.clientX, event.clientY);
    change(false, (now) => (now.scale > 1 ? WHOLE : byFinger.current && event.detail > 0 ? nearTo(place) : zoomAt(now, PRESSED, place)));
  };

  const down = (event: PointerEvent) => {
    stay(event);
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (fingers.current.size === 0) wasMoved.current = false;
    byFinger.current = event.pointerType === "touch";
    fingers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
  };
  const move = (event: PointerEvent) => {
    if (event.pointerType === "mouse" && event.buttons === 0) return up(event); // let go where nobody heard it
    stay(event);
    const from = fingers.current.get(event.pointerId);
    if (!from) return;
    const to = { x: event.clientX, y: event.clientY };
    if (!wasMoved.current && fingers.current.size === 1 && Math.hypot(to.x - from.x, to.y - from.y) < PRESS_PX) return;
    wasMoved.current = true;
    stage.current!.setPointerCapture(event.pointerId);
    fingers.current.set(event.pointerId, to);
    const [before, now] = [placeOf(from.x, from.y), placeOf(to.x, to.y)];
    const other = [...fingers.current].find(([id]) => id !== event.pointerId)?.[1];
    if (!other) return change(true, (seen) => movedBy(seen, now.x - before.x, now.y - before.y));
    const apart = (one: { x: number; y: number }) => Math.max(1, Math.hypot(one.x - other.x, one.y - other.y));
    const by = apart(to) / apart(from);
    const middle = placeOf((to.x + other.x) / 2, (to.y + other.y) / 2);
    change(true, (seen) => zoomAt(movedBy(seen, (now.x - before.x) / 2, (now.y - before.y) / 2), seen.scale * by, middle));
  };
  const up = (event: PointerEvent) => {
    stay(event);
    fingers.current.delete(event.pointerId);
    if (fingers.current.size === 0) setHeld(false);
  };

  const wheel = useEffectEvent((event: WheelEvent) => {
    event.preventDefault();
    if (!whole.current) return;
    const pixels = event.deltaY * (event.deltaMode === 0 ? 1 : 16);
    const by = Math.exp(-Math.max(-120, Math.min(120, pixels)) * (event.ctrlKey ? 0.01 : 0.003)); // Ctrl: two fingers on a trackpad
    const place = placeOf(event.clientX, event.clientY);
    change(true, (now) => zoomAt(now, now.scale * by, place));
  });
  const gesture = useRef(1);
  /** Two fingers on a trackpad in Safari. On a phone it says the same as the fingers, which count already. */
  const pinch = useEffectEvent((event: Event & { scale?: number; clientX?: number; clientY?: number }) => {
    event.preventDefault();
    if (event.type === "gesturestart") gesture.current = 1;
    if (event.type !== "gesturechange" || fingers.current.size > 0 || !event.scale || !whole.current) return;
    const by = event.scale / gesture.current;
    gesture.current = event.scale;
    const place = placeOf(event.clientX ?? 0, event.clientY ?? 0);
    change(true, (now) => zoomAt(now, now.scale * by, place));
  });
  const key = useEffectEvent((event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey || document.querySelector("dialog:modal")) return; // the sign-in window is above
    const arrow = ARROWS[event.key];
    const isOnChoice = event.target instanceof HTMLInputElement;
    if (event.key === "Escape" && isLarge) change(false, () => WHOLE);
    else if (event.key === "+" || event.key === "=") change(false, (now) => zoomAt(now, now.scale * STEP));
    else if (event.key === "-") change(false, (now) => zoomAt(now, now.scale / STEP));
    else if (arrow && isLarge && !isOnChoice) change(false, (now) => movedBy(now, arrow[0] * ARROW_STEP, arrow[1] * ARROW_STEP));
    else if (arrow && arrow[0] !== 0 && pictures.length > 1 && !isOnChoice) setChosen((index - arrow[0] + pictures.length) % pictures.length);
    else return;
    event.preventDefault();
    event.stopImmediatePropagation(); // before the window hears Escape and closes, and the page below an arrow
  });
  useEffect(() => {
    const element = stage.current!;
    const onWheel = (event: WheelEvent) => wheel(event);
    const onGesture = (event: Event) => pinch(event);
    const onKey = (event: KeyboardEvent) => key(event);
    element.addEventListener("wheel", onWheel, { passive: false });
    for (const name of ["gesturestart", "gesturechange", "gestureend"]) element.addEventListener(name, onGesture, { passive: false });
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const shape = picture?.otherShape ? shapes[picture.address] : CARD;
  return (
    <>
      {/* oxlint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events -- Escape and the button do the same */}
      <div
        ref={stage}
        className={pictures.length > 1 ? "picture-stage picture-stage--several" : "picture-stage"}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
        onTouchStart={stay}
        onTouchMove={stay}
        onTouchEnd={stay}
        onClick={({ target }) => {
          if (!wasMoved.current && !whole.current?.contains(target as Node)) onClose();
        }}
      >
        <div className="picture-place">
          {picture && (
            <button
              ref={whole}
              type="button"
              data-first
              className={["picture-whole", isLarge && "picture-whole--large", isLarge && held && "picture-whole--held"].filter(Boolean).join(" ")}
              aria-label={`${picture.alt}. ${isLarge ? "Show all of it" : "Go nearer"}`}
              style={{ "--shape": shape ?? CARD } as CSSProperties}
              onClick={press}
            >
              <span className={held ? "picture-moves picture-moves--held" : "picture-moves"} style={{ transform: `translate(${view.x * 100}%, ${view.y * 100}%) scale(${view.scale})` }}>
                {pictures.map((one, place) => (
                  <Image key={one.address} picture={one} behind={place !== index || (one.otherShape === true && shapes[one.address] === undefined)} onShape={(next) => setShapes((all) => ({ ...all, [one.address]: next }))} />
                ))}
              </span>
            </button>
          )}
        </div>
      </div>
      {pictures.length > 1 && (
        <div className="picture-choice">
          <Segmented label="Picture" value={`${index}`} options={pictures.map(({ name }, place) => ({ value: `${place}`, label: name }))} onChange={(value) => setChosen(Number(value))} />
        </div>
      )}
    </>
  );
}

function Image({ picture, behind, onShape }: { picture: LargeImage; behind: boolean; onShape: (shape: number) => void }) {
  const [failed, setFailed] = useState(0);
  const address = [picture.address, picture.small][failed];
  if (!address) return <span className="picture-none" data-behind={behind || undefined}>This picture could not be loaded</span>;
  return (
    <img
      src={address}
      alt=""
      draggable={false}
      data-behind={behind || undefined}
      style={picture.small ? { backgroundImage: `url("${picture.small}")` } : undefined}
      onLoad={({ currentTarget: { naturalWidth: width, naturalHeight: height } }) => onShape(width / height)}
      onError={() => {
        if (!picture.small) onShape(CARD);
        setFailed(failed + 1);
      }}
    />
  );
}
