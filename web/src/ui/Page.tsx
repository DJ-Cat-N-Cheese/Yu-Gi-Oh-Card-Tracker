import { type ReactNode, useEffect, useRef } from "react";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";
import { useTellTitle } from "./pageTitle";

let focusWanted = false;

/** The next page that appears puts the focus on its heading, e.g. after signing in. */
export function focusNextPage(): void {
  focusWanted = true;
}

interface PageProps {
  title: string;
  intro?: ReactNode;
  actions?: ReactNode;
  /** A column of its own on the left, e.g. the picture of a card. On a phone it comes first. */
  beside?: ReactNode;
  /** On a phone the actions take part in the order of the content. */
  bare?: boolean;
  /** A band over the whole width at the top, instead of the plain heading: what stands before the heading, and below it. */
  band?: { className: string; before: ReactNode; below: ReactNode } | undefined;
  /** What stands here is about to be replaced: paler after a moment, so that nobody takes it for the new one. */
  isOld?: boolean;
  children?: ReactNode;
}

/**
 * The frame of every page: its title in the browser tab, its heading, its main actions. On a phone the title stands in
 * the bar at the top, and the heading is only there for screen readers and the focus; with `beside` it is also shown.
 */
export function Page({ title, intro, actions, beside, bare = false, band, isOld = false, children }: PageProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useTellTitle(title);
  useEffect(() => {
    if (!focusWanted) return;
    focusWanted = false;
    heading.current?.focus({ preventScroll: true });
  }, []);
  const h1 = <h1 ref={heading} tabIndex={-1}>{title}</h1>;
  const main = (
    <>
      <title>{`${title} - OpenYuGi`}</title>
      {band ? <div className="page-band"><div className={band.className}>{band.before}<div>{h1}{band.below}</div></div></div> : (
      <div className={intro || actions ? "page-head" : "page-head page-head--bare"}>
        <div className={intro ? undefined : "page-title"}>
          {h1}
          {intro && <div className="small">{intro}</div>}
        </div>
        {actions}
      </div>
      )}
      {children}
    </>
  );
  const className = ["page", bare && !beside && "page--bare", isOld && "page--old"].filter(Boolean).join(" ");
  if (!beside) return <div className={className} aria-busy={isOld || undefined}>{main}</div>;
  return (
    <div className={`${className} page--beside`} aria-busy={isOld || undefined}>
      <div className="page-beside">{beside}</div>
      <div className="page-main">{main}</div>
    </div>
  );
}

/** Nothing to show, and what to do about it. */
export function Empty({ icon = "info", title, children, action }: { icon?: IconShape; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <Icon name={icon} />
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

/** Stands in for a page until it is built. Goes with the last one. */
export function NotBuiltYet({ title }: { title: string }) {
  return (
    <Page title={title}>
      <Empty title="This page is not built yet" />
    </Page>
  );
}
