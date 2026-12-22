import { useEffect, useRef } from "react";
import { Link, Outlet, ScrollRestoration, useLocation } from "react-router";

import { useSignOut } from "../data/session";
import { Icon } from "../ui/Icon";
import { Logo } from "../ui/Logo";
import { HistoryWarning } from "./HistoryWarning";
import { AREAS, DOCUMENTATION_URL, type Here, isAt, MORE, whereIs } from "./nav";

export function Shell() {
  const { pathname } = useLocation();
  const here = whereIs(pathname);
  useFocusOnNewPage(pathname);
  return (
    <div className="shell">
      <a className="skip btn btn--main" href="#content">
        Skip to content
      </a>
      <SideMenu here={here} />
      <div className="main">
        <AreaBar here={here} />
        <HistoryWarning />
        <main id="content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
      <BottomBar here={here} path={pathname} />
      <ScrollRestoration />
    </div>
  );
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

function SideMenu({ here }: { here: Here }) {
  const signOut = useSignOut();
  return (
    <nav className="side" aria-label="Main">
      <Link to="/" className="brand" aria-label="OpenYuGi, home">
        <Logo kind="wordmark" alt="" />
        <Logo kind="mark" alt="" className="brand-mark" />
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

/** Where the side menu does not show them: the sub-pages, and on a phone the area's name above them. */
function AreaBar({ here }: { here: Here }) {
  if (!here.area || here.area.pages.length === 0) return null;
  return (
    <>
      <header className="top">
        <span className="top-title">{here.area.label}</span>
      </header>
      <nav className="subtabs" aria-label={here.area.label}>
        {here.area.pages.map((page) => (
          <Link key={page.to} to={page.to} aria-current={page === here.page ? "page" : undefined}>
            {page.label}
          </Link>
        ))}
      </nav>
    </>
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
