import { type ReactNode, useEffect, useRef } from "react";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";

let focusWanted = false;

/** The next page that appears puts the focus on its heading, e.g. after signing in. */
export function focusNextPage(): void {
  focusWanted = true;
}

/** The frame of every page: its title in the browser tab, its heading, its main actions. */
export function Page({ title, intro, actions, children }: { title: string; intro?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!focusWanted) return;
    focusWanted = false;
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <div className="page">
      <title>{`${title} - OpenYuGi`}</title>
      <div className="page-head">
        <div>
          <h1 ref={heading} tabIndex={-1}>{title}</h1>
          {intro && <p className="small">{intro}</p>}
        </div>
        {actions}
      </div>
      {children}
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
