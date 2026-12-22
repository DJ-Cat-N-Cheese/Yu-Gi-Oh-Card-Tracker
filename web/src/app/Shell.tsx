import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Outlet, ScrollRestoration, useLocation } from "react-router";

import { useQueryClient } from "@tanstack/react-query";
import { useLiveChannel } from "../data/live";
import { useSession, useSignOut } from "../data/session";
import { undoLast } from "../data/lastUndo";
import { Icon } from "../ui/Icon";
import { Link } from "../ui/Link";
import { Logo } from "../ui/Logo";
import { loadOverlays, useOverlays } from "../ui/overlays/load";
import { CollectionChooser } from "./CollectionChooser";
import { HistoryWarning } from "./HistoryWarning";
import { whenQuiet } from "./idle";
import { AREAS, DOCUMENTATION_URL, type Here, isAt, MORE, whereIs } from "./nav";
import { loadQuickSearch, QuickSearch } from "./QuickSearch";
import { loadSignIn } from "./signIn";

/** Only for a new installation, so nobody else loads it. */
const DefaultPassword = lazy(() => import("./DefaultPassword"));

export function Shell() {
  const { data: session } = useSession();
  const [asksForPassword, setAsksForPassword] = useState(false);
  if (session?.default_password && !asksForPassword) setAsksForPassword(true); // stays until its window has closed
  const { pathname } = useLocation();
  const here = whereIs(pathname);
  useFocusOnNewPage(pathname);
  useLoadAhead();
  useUndoKey();
  useLiveChannel(useQueryClient());
  const { module: parts } = useOverlays(false);
  return (
    <div className="shell">
      <a className="skip btn btn--main" href="#content">
        Skip to content
      </a>
      <SideMenu here={here} />
      <div className="main">
        <TopBar here={here} />
        <SubTabs here={here} />
        <HistoryWarning />
        {asksForPassword && (
          <Suspense>
            <DefaultPassword />
          </Suspense>
        )}
        <main id="content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
      <BottomBar here={here} path={pathname} />
      <ScrollRestoration />
      {parts && <parts.Tips />}
    </div>
  );
}

/** Ctrl+Z takes back the last saved change. In a field and in a window it belongs to the text there. */
function useUndoKey(): void {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "z" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.repeat) return;
      if (event.target instanceof Element && event.target.closest("input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable], [role=dialog]")) return;
      undoLast();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

/** Without a page load, keyboard and screen reader would stay on the link. The heading takes the focus instead. */
function useFocusOnNewPage(pathname: string): void {
  const last = useRef(pathname);
  useEffect(() => {
    if (last.current === pathname) return;
    last.current = pathname;
    document.querySelector<HTMLElement>("#content h1")?.focus({ preventScroll: true });
  }, [pathname]);
}

/** Menus, windows, messages, the search and the sign-in window, while nothing else is going on. */
function useLoadAhead(): void {
  const client = useQueryClient();
  useEffect(
    () =>
      whenQuiet(client, () => {
        void loadOverlays();
        void loadSignIn();
        void loadQuickSearch();
      }),
    [client],
  );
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

function TopBar({ here }: { here: Here }) {
  return (
    <header className="top">
      <span className="top-title">{here.area?.label ?? "OpenYuGi"}</span>
      <QuickSearch look="field" />
      <QuickSearch look="icon" />
      <CollectionChooser />
    </header>
  );
}

/** Where the side menu does not show the sub-pages. */
function SubTabs({ here }: { here: Here }) {
  if (!here.area || here.area.pages.length === 0) return null;
  return (
    <nav className="subtabs" aria-label={here.area.label}>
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
  const scan = here.page?.to === "/scan";
  const tabs = [home, cards, undefined, decks].map((area) => {
    if (!area) {
      return (
        <Link key="scan" to="/scan" className="scan" aria-label="Scan" aria-current={scan ? "page" : undefined}>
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
