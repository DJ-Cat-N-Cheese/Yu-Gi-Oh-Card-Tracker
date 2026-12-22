import type { ReactNode } from "react";

import { Icon } from "./Icon";
import type { IconName } from "./icons";

const ICON: Record<"plain" | "good" | "warn" | "bad", IconName> = { plain: "info", good: "check", warn: "warning", bad: "warning" };

/** A message that belongs to a place on the page and stays there. */
export function Note({ kind = "plain", action, children }: { kind?: keyof typeof ICON; action?: ReactNode; children: ReactNode }) {
  return (
    <div className={kind === "plain" ? "note" : `note note--${kind}`}>
      <Icon name={ICON[kind]} />
      <div>{children}</div>
      {action}
    </div>
  );
}
