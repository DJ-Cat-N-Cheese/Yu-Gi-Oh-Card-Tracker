import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { type BlockerFunction, Outlet, ScrollRestoration, useBlocker, useLocation, useNavigate, useNavigationType } from "react-router";

import { useQueryClient } from "@tanstack/react-query";
import { useLiveChannel } from "../data/live";
import { useSession, useSignOut } from "../data/session";
import { undoLast } from "../data/lastUndo";
import { rememberCard } from "../data/recent";
import { closeNewest, isSomethingOpen } from "../ui/back";
import { IconButton } from "../ui/Button";
import { growFrom } from "../ui/grow";
import { loadLater } from "../ui/loadLater";
import { Icon } from "../ui/Icon";
import { Link } from "../ui/Link";
import { Logo } from "../ui/Logo";
import { loadOverlays, useOverlays } from "../ui/overlays/load";
import { usePageTitle } from "../ui/pageTitle";
import { CollectionChooser } from "./CollectionChooser";
import { HistoryWarning } from "./HistoryWarning";
import { whenQuiet } from "./idle";
import { AREAS, DOCUMENTATION_URL, type Here, isAt, MORE, whereIs } from "./nav";
import { loadQuickSearch, QuickSearch } from "./QuickSearch";
import { loadSignIn } from "./signIn";

/** Only for a new installation, so nobody else loads it. */
const DefaultPassword = lazy(() => import("./DefaultPassword"));
const StartNotes = lazy(() => import("./StartNotes"));
const guestLater = loadLater(() => import("../ui/guest/GuestAtLogo"));

export function Shell() {
  const { data: session } = useSession();
  const [asksForPassword, setAsksForPassword] = useState(false);
  if (session?.default_password && !asksForPassword) setAsksForPassword(true); // stays until its window has closed
  const { pathname } = useLocation();
  const here = whereIs(pathname);
  useFocusOnNewPage();
  useBackCloses();
  const isQuiet = useLoadAhead();
  useUndoKey();
  useEffect(() => {
    const card = /^\/cards\/(\d+)$/.exec(pathname);
    if (card) rememberCard(Number(card[1]));
  }, [pathname]);
  useLiveChannel(useQueryClient());
  const { module: parts } = useOverlays(false);
  const { module: guest } = guestLater.useLater(isQuiet);
  return (
    <div className="shell">
      <a className="skip btn btn--main" href="#content">
        Skip to content
      </a>
      <SideMenu here={here} />
      <div className="main">
        <TopBar here={here} path={pathname} />
        <SubTabs here={here} path={pathname} />
        <HistoryWarning />
        {asksForPassword && (
          <Suspense>
            <DefaultPassword />
          </Suspense>
        )}
        {(pathname === "/" || here.area?.label === "System") && (
          <Suspense>
            <StartNotes />
          </Suspense>
        )}
        <main id="content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
      <BottomBar here={here} path={pathname} />
      <ScrollRestoration />
      {parts && <parts.Tips />}
      {guest && <guest.GuestAtLogo />}
    </div>
  );
}

/** Ctrl+Z takes back the last saved change. In a field and in a window it belongs to the text there; a message is no such window. */
function useUndoKey(): void {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "z" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.repeat) return;
      if (event.target instanceof Element && event.target.closest("input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable], [role=dialog]:not(.toast)")) return;
      undoLast();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

const FIND_LINK_MS = 500;

/**
 * Without a page load, keyboard and screen reader would stay on the link. The heading takes the focus instead; after
 * going back it is the link that was pressed there.
 */
function useFocusOnNewPage(): void {
  const { pathname, key } = useLocation();
  const wentBack = useNavigationType() === "POP";
  const last = useRef({ pathname, key });
  const links = useRef(new Map<string, string>()); // by the key of the page it was pressed on
  const pressed = useRef<string>(null);
  useEffect(() => {
    const onClick = (event: MouseEvent) => {
      pressed.current = event.target instanceof Element ? (event.target.closest("#content a[href]")?.getAttribute("href") ?? null) : null;
    };
    document.addEventListener("click", onClick, { capture: true });
    return () => document.removeEventListener("click", onClick, { capture: true });
  }, []);
  useEffect(() => {
    const before = last.current;
    last.current = { pathname, key };
    if (before.pathname === pathname) return;
    if (!wentBack && pressed.current) links.current.set(before.key, pressed.current);
    pressed.current = null;
    const wanted = wentBack ? links.current.get(key) : undefined;
    const until = performance.now() + FIND_LINK_MS;
    let frame = 0;
    // A long list draws what is in view a moment after the page.
    const look = () => {
      const link = wanted && [...document.querySelectorAll<HTMLElement>("#content a[href]")].find((one) => one.getAttribute("href") === wanted);
      if (!link && wanted && performance.now() < until) frame = requestAnimationFrame(look);
      else {
        if (link) growFrom(link);
        (link || document.querySelector<HTMLElement>("#content h1"))?.focus({ preventScroll: true });
      }
    };
    look();
    return () => cancelAnimationFrame(frame);
  }, [pathname, key, wentBack]);
}

const whileOpen: BlockerFunction = ({ historyAction }) => historyAction === "POP" && isSomethingOpen();

function useBackCloses(): void {
  const blocker = useBlocker(whileOpen);
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    blocker.reset();
    // Under the sign-in window everything stays as it is.
    if (!document.querySelector("dialog:modal")) closeNewest();
  }, [blocker]);
}

/** Menus, windows, messages, the search and the sign-in window, while nothing else is going on. True from then on. */
function useLoadAhead(): boolean {
  const client = useQueryClient();
  const [isQuiet, setIsQuiet] = useState(false);
  useEffect(
    () =>
      whenQuiet(client, () => {
        void loadOverlays();
        void loadSignIn();
        void loadQuickSearch();
        setIsQuiet(true);
      }),
    [client],
  );
  return isQuiet;
}

function SideMenu({ here }: { here: Here }) {
  const signOut = useSignOut();
  return (
    <nav className="side" aria-label="Main">
      <Link to="/" className="brand" aria-label="OpenYuGi, home">
        <Logo kind="name" alt="" />
        <Logo kind="animal" alt="" className="brand-mark" />
      </Link>
      {AREAS.map((area) => {
        const open = area === here.area;
        const isPage = open && area.pages.length === 0;
        return (
          <div key={area.to}>
            <Link to={area.to} className={open ? "nav on" : "nav"} aria-current={isPage ? "page" : open || undefined}>
              <Icon name={area.icon} />
              {area.label}
            </Link>
            {open && area.pages.length > 0 && (
              <div className="subnav">
                {area.pages.map((page) => (
                  <Link key={page.to} to={page.to} className="nav" aria-current={page === here.page ? "page" : undefined}>
                    {page.label}
                  </Link>
                ))}
              </div>
            )}
          </div>
        );
      })}
      <div className="side-end">
        <a className="nav" href={DOCUMENTATION_URL} target="_blank" rel="noreferrer">
          <Icon name="info" />
          Docs<span className="sr"> (opens a new tab)</span>
        </a>
        <button type="button" className="nav" disabled={signOut.isPending} onClick={() => signOut.mutate()}>
          <Icon name="signOut" />
          Log out
        </button>
      </div>
    </nav>
  );
}

/** A page below one of the menu, such as a card or a deck. */
const isDeep = ({ page }: Here, path: string): boolean => page !== undefined && page.to !== path;

/** On a phone it has the title of the page, and below the pages of the menu a way back instead of the collection. */
function TopBar({ here, path }: { here: Here; path: string }) {
  const title = usePageTitle() ?? here.page?.label ?? "OpenYuGi";
  const navigate = useNavigate();
  // Without a page before it, for example from a shared link, back is the list it belongs to.
  const back = () => ((window.history.state as { idx?: number } | null)?.idx ? navigate(-1) : navigate(here.page!.to, { replace: true }));
  return (
    <header className={isDeep(here, path) ? "top top--deep" : "top"}>
      {isDeep(here, path) && <span className="top-back"><IconButton icon="back" label="Back" onClick={() => void back()} /></span>}
      <span className="top-title" aria-hidden="true">{path === "/" ? <Logo kind="name" alt="" className="top-logo" /> : title}</span>
      <QuickSearch look="field" />
      <CollectionChooser path={path} />
      <QuickSearch look="icon" />
    </header>
  );
}

/** Where the side menu does not show the sub-pages. */
function SubTabs({ here, path }: { here: Here; path: string }) {
  if (!here.area || here.area.pages.length === 0) return null;
  return (
    <nav className={isDeep(here, path) ? "subtabs subtabs--deep" : "subtabs"} aria-label={here.area.label}>
      {here.area.pages.map((page) => (
        <Link key={page.to} to={page.to} aria-current={page === here.page ? "page" : undefined}>
          {page.label}
        </Link>
      ))}
    </nav>
  );
}

function BottomBar({ here, path }: { here: Here; path: string }) {
  const [home, cards, , decks] = AREAS;
  const scan = here.area?.to === "/scan"; // Review, Add by hand and Import belong to it
  const tabs = [home, cards, undefined, decks].map((area) => {
    if (!area) {
      return (
        <Link key="scan" to="/scan" className="scan" aria-label="Scan" aria-current={scan ? (here.page?.to === "/scan" ? "page" : true) : undefined}>
          <Icon name="camera" />
        </Link>
      );
    }
    return (
      <Link key={area.to} to={area.to} aria-current={here.area === area ? (isAt(area, path) ? "page" : true) : undefined}>
        <Icon name={area.icon} />
        {area.label}
      </Link>
    );
  });
  const elsewhere = path === MORE || (!scan && here.area !== undefined && ![home, cards, decks].includes(here.area));
  return (
    <nav className="tabbar" aria-label="Main">
      {tabs}
      <Link to={MORE} aria-current={path === MORE ? "page" : elsewhere || undefined}>
        <Icon name="more" />
        More
      </Link>
    </nav>
  );
}
