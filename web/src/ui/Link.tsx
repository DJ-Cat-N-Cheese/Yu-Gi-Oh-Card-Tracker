import type { ComponentProps } from "react";
import { useHref, useLinkClickHandler } from "react-router";

export interface LinkProps extends Omit<ComponentProps<"a">, "href"> {
  /** An address of the app. */
  to: string;
}

/**
 * A link inside the app; use it instead of the router's own, which brings a loader of its own for pages ahead that
 * the first load has no room for. A press with Ctrl, ⌘ or the middle button opens a new tab, as everywhere.
 */
export function Link({ to, onClick, ...rest }: LinkProps) {
  const follow = useLinkClickHandler<HTMLAnchorElement>(to);
  return (
    // oxlint-disable-next-line jsx-a11y/anchor-has-content -- the content is in `rest`
    <a
      {...rest}
      href={useHref(to)}
      onClick={(event) => {
        onClick?.(event);
        if (!event.defaultPrevented) follow(event);
      }}
    />
  );
}
