import { type RefObject, useEffect, useEffectEvent } from "react";
import { useLocation } from "react-router";

import { today } from "../../data/money";
import { usePreferences } from "../../data/preferences";
import { isSomethingOpen } from "../back";
import { decide, keepDiary, readDiary, shortKey } from "./calendar";

/* The Cardmadillo of the logo comes by now and then. It says nothing and nothing depends on it: hidden from screen
   readers, out of the tab order, never over text. `guest: false` in the preferences keeps it away. */

const load = () => import("./cardmadillo.js").then(async (guest) => {
  await import("./cardmadillo.css");
  return guest;
});
const AFTER_MS = 10_000;
const QUIET_MS = 4_000;
/** Pages where something may be running that must not be disturbed. */
const isBusyPage = (path: string): boolean => /^\/(scan|import)(\/|$)/.test(path);

/** On a phone it runs on the bar at the bottom and jumps over the camera button. */
function way(): { bottom?: number; over?: { x: number; h: number } } {
  const bar = document.querySelector(".tabbar")?.getBoundingClientRect();
  const camera = document.querySelector(".tabbar .scan")?.getBoundingClientRect();
  if (!bar || bar.height === 0 || !camera) return {};
  return { bottom: Math.round(window.innerHeight - bar.top), over: { x: camera.left + camera.width / 2, h: Math.max(0, bar.top - camera.top) } };
}

/** Five quick taps on the logo. The taps do what they always do. Used once, by the frame. */
export function useGuestAtLogo(): void {
  const { pathname } = useLocation();
  const wanted = usePreferences()?.guest !== false;
  useEffect(() => {
    if (!wanted || isBusyPage(pathname)) return;
    let ended = false;
    let running: { stop: () => void } | false = false;
    const leave: (() => void)[] = [];
    const start = setTimeout(() => void load().then(({ hide, run }) => {
      if (ended) return;
      for (const logo of document.querySelectorAll(".brand, .top-logo")) leave.push(hide(logo, () => { running = run(way()); }));
    }, () => undefined), QUIET_MS / 4);
    return () => {
      ended = true;
      clearTimeout(start);
      leave.forEach((stop) => stop());
      if (running) running.stop();
    };
  }, [wanted, pathname]);
}

/** At most once a day it walks over the bar, or it runs because the collection has grown past a mark. */
export function useGuestVisit(bar: RefObject<HTMLElement | null>, heading: RefObject<HTMLElement | null>, collection: string | undefined, copies: number): void {
  const wanted = usePreferences()?.guest !== false;
  const come = useEffectEvent(async (left: () => boolean): Promise<(() => void) | undefined> => {
    const { diary, does } = decide(readDiary(), today(), Math.random(), collection && shortKey(collection), copies);
    if (!keepDiary(diary) || does === "nothing") return undefined;
    const guest = await load();
    if (left() || !bar.current || !heading.current) return undefined;
    if (does === "run") {
      const running = guest.run(way());
      return running ? running.stop : undefined;
    }
    const walk = guest.mount(bar.current, heading.current);
    walk.visit();
    return walk.destroy;
  });
  useEffect(() => {
    if (!wanted || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const since = performance.now();
    let last = since;
    let ended = false;
    let end: (() => void) | undefined;
    const input = () => void (last = performance.now());
    const events = ["pointerdown", "pointermove", "keydown", "wheel", "touchmove"] as const;
    events.forEach((name) => window.addEventListener(name, input, { passive: true }));
    const inView = () => {
      const box = bar.current?.getBoundingClientRect();
      return box !== undefined && box.top >= 130 && box.bottom <= window.innerHeight - 90;
    };
    const timer = setInterval(() => {
      const now = performance.now();
      if (document.hidden || now - since < AFTER_MS || now - last < QUIET_MS || !inView() || isSomethingOpen() || document.querySelector("[role=dialog], dialog[open]")) return;
      clearInterval(timer);
      come(() => ended).then((stop) => {
        if (ended) stop?.();
        else end = stop;
      }, () => undefined); // it is not missed
    }, 1000);
    return () => {
      ended = true;
      clearInterval(timer);
      events.forEach((name) => window.removeEventListener(name, input));
      end?.();
    };
  }, [wanted, bar]);
}
