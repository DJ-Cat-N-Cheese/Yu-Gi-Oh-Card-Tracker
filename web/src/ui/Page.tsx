import type { ReactNode } from "react";

import { Icon } from "./Icon";
import type { IconName } from "./icons";

/** The frame of every page: its title in the browser tab, its heading, its main actions. */
export function Page({ title, intro, actions, children }: { title: string; intro?: ReactNode; actions?: ReactNode; children?: ReactNode }) {
  return (
    <div className="page">
      <title>{`${title} - OpenYuGi`}</title>
      <div className="page-head">
        <div>
          <h1 tabIndex={-1}>{title}</h1>
          {intro && <p className="small">{intro}</p>}
        </div>
        {actions}
      </div>
      {children}
    </div>
  );
}

/** Nothing to show, and what to do about it. */
export function Empty({ icon = "info", title, children, action }: { icon?: IconName; title: string; children?: ReactNode; action?: ReactNode }) {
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
