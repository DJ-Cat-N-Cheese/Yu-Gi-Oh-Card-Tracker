import type { ComponentProps } from "react";
import { useHref, useLinkClickHandler } from "react-router";

import { ahead } from "./ahead";
import { growFrom } from "./grow";

export interface LinkProps extends Omit<ComponentProps<"a">, "href"> {
  /** An address of the app. */
  to: string;
  /** The picture in it grows into the page; see `grow.ts`. */
  grows?: boolean;
}

const HOVER_MS = 80;
let hover: ReturnType<typeof setTimeout> | undefined;

/**
 * A link inside the app; use it instead of the router's own, which brings a loader of its own for pages ahead that
 * the first load has no room for. A press with Ctrl, ⌘ or the middle button opens a new tab, as everywhere. The page
 * starts to load when a finger or the mouse button goes down, or when the mouse rests on it.
 */
export function Link({ to, grows = false, onClick, onPointerDown, onPointerEnter, onPointerLeave, ...rest }: LinkProps) {
  const follow = useLinkClickHandler<HTMLAnchorElement>(to, { viewTransition: grows });
  return (
    // oxlint-disable-next-line jsx-a11y/anchor-has-content -- the content is in `rest`
    <a
      {...rest}
      href={useHref(to)}
      onPointerDown={(event) => {
        onPointerDown?.(event);
        if (event.button === 0) ahead(to);
      }}
      onPointerEnter={(event) => {
        onPointerEnter?.(event);
        clearTimeout(hover);
        if (event.pointerType === "mouse") hover = setTimeout(ahead, HOVER_MS, to);
      }}
      onPointerLeave={(event) => {
        onPointerLeave?.(event);
        clearTimeout(hover);
      }}
      onClick={(event) => {
        onClick?.(event);
        if (event.defaultPrevented) return;
        follow(event);
        if (grows && event.defaultPrevented) growFrom(event.currentTarget); // the router took it, so it is no new tab
      }}
    />
  );
}
