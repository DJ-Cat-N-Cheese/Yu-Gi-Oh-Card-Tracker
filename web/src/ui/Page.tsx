import { type ReactNode, useEffect, useRef } from "react";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";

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
  /** On a phone the content starts at the top: the title is only read out, and the actions take part in its order. */
  bare?: boolean;
  children?: ReactNode;
}

/** The frame of every page: its title in the browser tab, its heading, its main actions. */
export function Page({ title, intro, actions, beside, bare = false, children }: PageProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!focusWanted) return;
    focusWanted = false;
    heading.current?.focus({ preventScroll: true });
  }, []);
  const main = (
    <>
      <title>{`${title} - OpenYuGi`}</title>
      <div className="page-head">
        <div>
          <h1 ref={heading} tabIndex={-1}>{title}</h1>
          {intro && <div className="small">{intro}</div>}
        </div>
        {actions}
      </div>
      {children}
    </>
  );
  if (!beside) return <div className={bare ? "page page--bare" : "page"}>{main}</div>;
  return (
    <div className="page page--beside">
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
