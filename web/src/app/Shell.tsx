import { type ComponentType, lazy, type RefObject, Suspense, useEffect, useRef, useState } from "react";
import { type BlockerFunction, Outlet, ScrollRestoration, useBlocker, useLocation, useNavigationType } from "react-router";

import { useQueryClient } from "@tanstack/react-query";
import { useLiveChannel } from "../data/live";
import { useSession, useSignOut } from "../data/session";
import { closeNewest, isSomethingOpen } from "../ui/back";
import { IconButton } from "../ui/Button";
import { growFrom } from "../ui/grow";
import { Icon } from "../ui/Icon";
import { Link } from "../ui/Link";
import { loadLater } from "../ui/loadLater";
import { pressEarly } from "../ui/guest/early";
import { Logo } from "../ui/Logo";
import { loadOverlays, useOverlays } from "../ui/overlays/load";
import { usePageTitle } from "../ui/pageTitle";
import { styled } from "../ui/styled";
import { CollectionChooser } from "./CollectionChooser";
import { whenQuiet } from "./idle";
import { AREAS, DOCUMENTATION_URL, type Here, isAt, MORE, whereIs } from "./nav";
import { loadQuickSearch, QuickSearch } from "./QuickSearch";
import { signInPage } from "./signIn";
import { useWayBack, type WayBack } from "./wayBack";

/** Only for a new installation, so nobody else loads it. */
// A note that cannot be loaded stays away: it must not take the menu with it.
const none = (): { default: ComponentType } => ({ default: () => null });
const DefaultPassword = lazy(() => styled(import("./DefaultPassword") as Promise<{ default: ComponentType }>).catch(none));
const StartNotes = lazy(() => styled(import("./StartNotes") as Promise<{ default: ComponentType }>).catch(none));
const afterStart = loadLater(() => import("./AfterStart"));

export function Shell() {
  const { data: session } = useSession();
  const [asksForPassword, setAsksForPassword] = useState(false);
  if (session?.default_password && !asksForPassword) setAsksForPassword(true); // stays until its window has closed
  const { pathname } = useLocation();
  const here = whereIs(pathname);
  useFocusOnNewPage();
  useBackCloses();
  useLoadAhead();
  useLiveChannel(useQueryClient());
  const { module: rest } = afterStart.useLater(false);
  const { module: parts } = useOverlays(false);
  const back = useWayBack(here);
  const notes = useClearOfNotes();
  return (
    <div className="shell">
      {/* The browser would make a step in its history of it, and the way back goes by those. */}
      <a
        className="skip btn btn--main"
        href="#content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("content")?.focus();
        }}
      >
        Skip to content
      </a>
      <SideMenu here={here} path={pathname} />
      <div className="main">
        <TopBar here={here} path={pathname} back={back} />
        <SubTabs here={here} path={pathname} />
        {back && <BackLink {...back} />}
        <main id="content" tabIndex={-1}>
          <Outlet />
        </main>
        {/* They come later than the page. Below it they push nothing, and they stay in view at the lower edge. */}
        <div className="shell-notes" ref={notes}>
          {rest && <rest.AfterStart />}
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
        </div>
      </div>
      <BottomBar here={here} path={pathname} />
      <ScrollRestoration />
      {parts && <parts.Tips />}
    </div>
  );
}

/** The notes lie over the page at its lower edge: what is scrolled into sight stays above them. */
function useClearOfNotes(): RefObject<HTMLDivElement | null> {
  const notes = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = notes.current!;
    const root = document.documentElement;
    let frame = 0;
    // Written in the next frame: a style of the whole page changed while sizes are told out makes Safari report a loop.
    const watch = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const height = element.offsetHeight;
        root.style.scrollPaddingBottom = height ? `${height + (parseFloat(getComputedStyle(element).bottom) || 0)}px` : "";
      });
    });
    watch.observe(element);
    return () => {
      watch.disconnect();
      cancelAnimationFrame(frame);
      root.style.scrollPaddingBottom = "";
    };
  }, []);
  return notes;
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
        // A page that was slow to come does not take the focus from the search or menu that was opened meanwhile.
        if (!isSomethingOpen()) (link || document.querySelector<HTMLElement>("#content h1"))?.focus({ preventScroll: true });
      }
    };
    look();
    return () => cancelAnimationFrame(frame);
  }, [pathname, key, wentBack]);
}

const whileOpen: BlockerFunction = ({ historyAction }) => historyAction === "POP" && isSomethingOpen();

function useBackCloses(): void {
  const blocker = useBlocker(whileOpen);
  const { key } = useLocation();
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    blocker.reset();
    // Under the sign-in window everything stays as it is.
    if (document.querySelector("dialog:modal")) return;
    // The router is still leading the browser back to this page. A window that opens another address when it closes
    // would write that into the wrong place of the history.
    const isHere = () => ((window.history.state as { key?: string } | null)?.key ?? "default") === key;
    if (isHere()) closeNewest();
    else window.addEventListener("popstate", closeNewest, { once: true });
  }, [blocker, key]);
}

/** Menus, windows, messages and the search, while nothing else is going on. */
function useLoadAhead(): void {
  const client = useQueryClient();
  useEffect(
    () =>
      whenQuiet(client, () => {
        void loadOverlays();
        void loadQuickSearch();
        void afterStart.start();
        void signInPage.start();
      }),
    [client],
  );
}

function SideMenu({ here, path }: { here: Here; path: string }) {
  const signOut = useSignOut();
  return (
    <nav className="side" aria-label="Main">
      <Link to="/" className="brand" aria-label="OpenYuGi, home" onClick={path === "/" ? pressEarly : undefined}>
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

/** Above the page, where the bar has no room for it: the page somebody came from, by its name. */
function BackLink({ title, to, go }: WayBack) {
  return (
    <nav className="way-back" aria-label="Way back">
      <a
        className="btn btn--small"
        href={to}
        onClick={(event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return; // a new tab
          event.preventDefault();
          go();
        }}
      >
        <Icon name="back" /><span className="sr">Back to </span><span>{title}</span>
      </a>
    </nav>
  );
}

/** On a phone it has the title of the page, and below the pages of the menu a way back instead of the collection. */
function TopBar({ here, path, back }: { here: Here; path: string; back: WayBack | undefined }) {
  const title = usePageTitle() ?? here.page?.label ?? "OpenYuGi";
  return (
    <header className={isDeep(here, path) ? "top top--deep" : "top"}>
      {back && <span className="top-back"><IconButton icon="back" label={`Back to ${back.title}`} onClick={back.go} /></span>}
      <span className="top-title" aria-hidden="true">{path === "/" ? <Logo kind="name" alt="" className="top-logo" onClick={pressEarly} /> : title}</span>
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
  const scan = here.area?.to === "/scan"; // Review, Add or remove and Import belong to it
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
